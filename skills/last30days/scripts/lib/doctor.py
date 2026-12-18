"""Unified `doctor` health surface: aggregate, tier rollup, render (U4).

One command answers "what's broken, what's serving, and what do I run to
fix it" by composing the existing health layers instead of replacing them:

- U1 ``lib/health.py``      dependency probes (ok/missing/broken/timeout)
- U2 ``lib/backends.py``    chain descriptors + "will use" prediction
- U3 ``lib/prescriptions.py`` the single remediation vocabulary
- ``lib/pipeline.diagnose`` + ``lib/permission_preflight`` for the
  engine-level availability and permission summary

The legacy ``--diagnose`` / ``--preflight`` flags keep their frozen JSON
shapes (see ``tests/test_diagnose_compat.py``); anything new appears ONLY
in ``doctor --json``.

Tier rollup (the R1 machine contract). Per source, ``tier`` is the
four-value rollup and ``status`` preserves the most specific state:

| condition                                            | status        | tier  |
|------------------------------------------------------|---------------|-------|
| probes pass, credentials (if any) present            | ok            | ok    |
| usable but degraded (fallback serving, partial)      | degraded      | warn  |
| opt-in not enabled / key-gated unconfigured          | opt-in /      | off   |
|                                                      | unconfigured  |       |
| configured but missing / broken / timeout / error    | that status   | error |

Semantics and guarantees:

- ``active_backend`` is a PREDICTION ("will use"), never an observation
  (KTD 4). Reddit is conditional mode: honest wording, no single winner.
- On a native-search host with no web keys, engine-side web search is
  intentionally off — doctor reports tier ``off`` with a host-native note,
  never a false-alarm error. Web search has NO env pin, only the
  ``--web-backend`` flag; the record says so.
- No cookie reads (plan-only, like ``--diagnose``); no secret values
  anywhere — key presence is booleans only.
- Per-source exception isolation: one failing probe becomes that source's
  ``error`` record; it can never blank the report.
- Reporting problems is a successful run: the exit code is always 0.
"""

from __future__ import annotations

import concurrent.futures
import datetime
import hashlib
import json
import os
import shutil
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import (
    amazon,
    backends,
    brightdata,
    deepline,
    digg,
    env,
    health,
    http,
    linkedin,
    prescriptions,
    private_files,
    proxy,
    reddit_health,
    rust_accel,
    treg,
    trustpilot,
    x_api,
)
from .backends import TIER_ERROR, TIER_OK, TIER_WARN

# Rollup tiers (R1). ok/warn/error are U2's; only "off" is doctor's own.
TIER_OFF = "off"

# Specific statuses and the rollup row each maps to. The doctor-local
# statuses "opt-in" and "unconfigured" have no health constant.
TIER_BY_STATUS: Dict[str, str] = {
    health.OK: TIER_OK,
    health.DEGRADED: TIER_WARN,
    "opt-in": TIER_OFF,
    "unconfigured": TIER_OFF,
    "excluded": TIER_OFF,
    health.MISSING: TIER_ERROR,
    health.BROKEN: TIER_ERROR,
    health.TIMEOUT: TIER_ERROR,
    health.ERROR: TIER_ERROR,
}

# Tier -> glyph, still used by the cached-report shape validator to confirm a
# record carries a known tier. The user-facing render uses AUDIT_GLYPHS below.
GLYPHS = {TIER_OK: "✓", TIER_WARN: "!", TIER_OFF: "○", TIER_ERROR: "✗"}

# Four-state audit (R1). A presentation layer derived from the tier rollup +
# last-run evidence + optional live probe - it augments the per-source records,
# it does not replace them (the tier/status fields stay in the record and JSON).
AUDIT_WORKING = "working"
AUDIT_UNVERIFIED = "unverified"
AUDIT_NOT_WORKING = "not-working"
AUDIT_COULD_BE_ON = "could-be-on"

AUDIT_GLYPHS = {
    AUDIT_WORKING: "●",       # ●
    AUDIT_UNVERIFIED: "◐",    # ◐
    AUDIT_NOT_WORKING: "✕",   # ✕
    AUDIT_COULD_BE_ON: "○",   # ○
}

AUDIT_GROUPS = (
    (AUDIT_WORKING, "WORKING"),
    (AUDIT_UNVERIFIED, "TURNED ON - UNVERIFIED"),
    (AUDIT_NOT_WORKING, "NOT WORKING"),
    (AUDIT_COULD_BE_ON, "COULD BE ON"),
)

# Sources that need neither credentials nor a CLI: they always serve, so with
# no run evidence and no probe they are WORKING, not UNVERIFIED. Reddit is not
# one: every anonymous Reddit route closed in 2026, and its keyless floor rides
# third-party web search and an archive that can each refuse this network, so
# it is WORKING only on run or probe evidence.
KEYLESS_ALWAYS_ON = frozenset(
    {"hackernews", "polymarket", "github", "library"}
)

# Fresh-run outcome states -> audit bucket for a tier-ok source. Anything not
# listed here (error / timeout / rate-limited / auth-failed / unreachable /
# schema-drift) means the source ran and failed -> NOT WORKING.
_RUN_WORKING_STATES = frozenset({health.OK, health.NO_RESULTS})
_RUN_UNVERIFIED_STATES = frozenset({health.PARTIAL, health.SKIPPED_UNCONFIGURED})


def audit_state(
    name: str,
    record: Dict[str, Any],
    run_outcome: Optional[Dict[str, Any]] = None,
    probe_result: Optional[Dict[str, Any]] = None,
) -> str:
    """Map a source's (tier, run evidence, probe) to one of four audit states.

    Precedence: a failing/degraded tier is NOT WORKING regardless of history;
    an off tier (opt-in / unconfigured) is COULD BE ON. For a tier-ok source,
    fresh run evidence wins (ok/no-results -> WORKING; partial/skipped ->
    UNVERIFIED; any error/timeout/rate-limit/etc -> NOT WORKING), then a live
    probe, then the keyless-always-on fallback, else UNVERIFIED.
    """
    tier = record.get("tier")
    if tier in (TIER_ERROR, TIER_WARN):
        return AUDIT_NOT_WORKING
    if tier == TIER_OFF:
        return AUDIT_COULD_BE_ON
    # tier ok
    if run_outcome:
        state = run_outcome.get("state")
        if state in _RUN_WORKING_STATES:
            return AUDIT_WORKING
        if state in _RUN_UNVERIFIED_STATES:
            return AUDIT_UNVERIFIED
        return AUDIT_NOT_WORKING
    if probe_result is not None:
        if probe_result.get("partial"):
            return AUDIT_UNVERIFIED
        if probe_result.get("ok"):
            return AUDIT_WORKING
        # A transient refusal (host rate-limited THIS probe) is not evidence the
        # source is broken: the lane retries with backoff and serves fine. Report
        # it as unverified instead of claiming a working source is down.
        if probe_result.get("transient"):
            return AUDIT_UNVERIFIED
        return AUDIT_NOT_WORKING
    if name in KEYLESS_ALWAYS_ON:
        return AUDIT_WORKING
    return AUDIT_UNVERIFIED

# Report order: chained sources first, then free, then key-gated/opt-in.
SOURCE_ORDER = (
    "reddit",
    "x",
    "youtube",
    "podcasts",
    "web",
    "hackernews",
    "polymarket",
    "github",
    "devto",
    "v2ex",
    "juejin",
    "digg",
    "techmeme",
    "news_rss",
    "arxiv",
    "yahoo_finance",
    "trustpilot",
    "amazon",
    "meta_ads",
    "tiktok",
    "instagram",
    "threads",
    "telegram",
    "bluesky",
    "truthsocial",
    "perplexity",
    "linkedin",
    "deepline",
    "pinterest",
    "xiaohongshu",
    "jobs",
    "patents",
    "library",
)

# Sources whose availability depends on a downloaded CLI binary. doctor probes
# each (installed AND functional, via health.probe_dependency) and surfaces a
# per-source marker plus a dedicated CLI-health block (R2). Everything not
# listed is keyless - it needs no CLI. gh is OPTIONAL for GitHub (the REST tier
# works without it), so its absence is a note, never a failure.
CLI_DEPENDENCIES = {
    "youtube": "yt-dlp",
    "podcasts": "yt-dlp",
    "digg": "digg-pp-cli",
    "techmeme": "techmeme-pp-cli",
    "news_rss": "news-rss-pp-cli",
    "arxiv": "arxiv-pp-cli",
    "yahoo_finance": "yahoo-finance-pp-cli",
    "trustpilot": "trustpilot-pp-cli",
    # The only entry that also needs auth; _amazon_record reports the
    # installed-but-unauthenticated state the shared CLI helper cannot.
    "amazon": "brightdata",
    "github": "gh",
}
_OPTIONAL_CLI_SOURCES = frozenset({"github"})

# Key-presence booleans for the setup block. NEVER values.
KEY_PRESENCE_VARS = (
    "SCRAPECREATORS_API_KEY",
    "XAI_API_KEY",
    "XQUIK_API_KEY",
    "X_BEARER_TOKEN",
    "DEEPLINE_API_KEY",
    "TREG_API_KEY",
    "BRIGHTDATA_API_KEY",
    "BRAVE_API_KEY",
    "EXA_API_KEY",
    "SERPER_API_KEY",
    "PARALLEL_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "PERPLEXITY_API_KEY",
    "GITHUB_TOKEN",
    "TRUTHSOCIAL_TOKEN",
    "BSKY_APP_PASSWORD",
)

# Failing statuses ranked most-specific-first for chained rollups: a broken
# shim outranks a timeout outranks a generic error when naming the source's
# status (all three roll up to tier error regardless).
_SPECIFIC_FAILURES = (health.BROKEN, health.TIMEOUT, health.ERROR)


def _fix_text(entry: prescriptions.Prescription) -> str:
    """Render a registry entry as one actionable fix line (NL + CLI forms)."""
    if entry.fix_cli and entry.fix_cli not in entry.fix_nl:
        return f"{entry.fix_nl} (cli: {entry.fix_cli})"
    return entry.fix_nl


def _record(
    *,
    status: str,
    mode: str = "single",
    backends_list: Optional[List[Dict[str, Any]]] = None,
    active_backend: Optional[str] = None,
    fix: str = "",
    requires: str = "",
    note: str = "",
    detail: str = "",
    pin_var: Optional[str] = None,
    pin_flag: Optional[str] = None,
    pinned: bool = False,
) -> Dict[str, Any]:
    return {
        "tier": TIER_BY_STATUS[status],
        "status": status,
        "mode": mode,
        "backends": backends_list,
        "active_backend": active_backend,
        "fix": fix,
        "requires": requires,
        "note": note,
        "detail": detail,
        "pin_var": pin_var,
        "pin_flag": pin_flag,
        "pinned": pinned,
    }


# ---------------------------------------------------------------------------
# Chained sources (via U2 descriptors)
# ---------------------------------------------------------------------------

def _finding_json(finding: backends.BackendFinding) -> Dict[str, Any]:
    return {
        "name": finding.name,
        "status": finding.status,
        "detail": finding.detail,
        "requires": finding.requires,
        "fix": finding.prescription,
    }


def _host_native_web_note(config: Dict[str, Any]) -> str:
    """Doctor-local note when the host's own web search serves this run.

    Keys on LAST30DAYS_NATIVE_SEARCH (via env.is_native_search) AND on
    CLAUDECODE as a host signal - Claude Code always exposes a web-search tool,
    but `doctor` run in a plain shell never sees the LAST30DAYS_NATIVE_SEARCH
    the engine exports only for its own run, so without the CLAUDECODE signal it
    would mislabel a fine setup as "degraded/keyless". Messaging only: it does
    not change env.is_native_search or the engine's keyless-floor behavior. The
    note names the signal actually detected so it never cites an env var the
    user did not set.
    """
    if env.is_native_search(config):
        return (
            "host-native search active (LAST30DAYS_NATIVE_SEARCH): the host's "
            "own web search serves this run; set a web key only if you want "
            "engine-side web search"
        )
    if config.get("CLAUDECODE") or os.environ.get("CLAUDECODE"):
        return (
            "host-native web search active (Claude Code): the host's own web "
            "search serves this run; set a web key only if you want "
            "engine-side web search"
        )
    return ""


def _chained_record(source: str, config: Dict[str, Any]) -> Dict[str, Any]:
    descriptor = backends.get_descriptor(source)
    res = backends.resolve(source, config)
    findings_json = [_finding_json(f) for f in res.findings]
    common = dict(
        mode=res.mode,
        backends_list=findings_json,
        active_backend=res.active_backend,
        pin_var=descriptor.pin_var,
        pin_flag=descriptor.pin_flag,
        pinned=res.pinned,
    )

    if res.mode == backends.MODE_CONDITIONAL:
        # Reddit: honest conditional wording (U2, verbatim), never a winner.
        return _record(status=health.OK, note=res.conditional,
                       requires=res.findings[0].requires if res.findings else "",
                       **common)

    by_name = {f.name: f for f in res.findings}
    if res.tier == backends.TIER_OK:
        active = by_name.get(res.active_backend)
        return _record(status=health.OK, note=res.summary,
                       requires=active.requires if active else "", **common)

    # On a native-search host, only unpinned engine web lanes are dormant.
    # Check before WARN so the unpinned keyless floor gets the host note.
    if source == "web" and not res.pinned:
        host_note = _host_native_web_note(config)
        if host_note:
            return _record(
                status="unconfigured",
                note=host_note,
                requires=res.findings[0].requires if res.findings else "",
                **common,
            )

    if res.tier == backends.TIER_WARN:
        active = by_name.get(res.active_backend)
        return _record(status=health.DEGRADED, note=res.summary,
                       detail=active.detail if active else "",
                       fix=res.prescription,
                       requires=active.requires if active else "", **common)

    # res.tier == error: when explicitly pinned, attribute status/detail/requires/fix
    # strictly to the pinned backend rather than unrelated chain entries.
    if res.pinned and res.pin in by_name:
        pinned_finding = by_name[res.pin]
        pin_status = (
            pinned_finding.status
            if pinned_finding.status in TIER_BY_STATUS
            else health.ERROR
        )
        return _record(
            status=pin_status,
            fix=pinned_finding.prescription or res.prescription,
            detail=pinned_finding.detail,
            requires=pinned_finding.requires,
            **common,
        )

    # Unpinned error: separate "nothing configured" (tier off) from
    # "configured but broken" (tier error).
    if res.findings and all(f.status == health.MISSING for f in res.findings):
        return _record(
            status="unconfigured",
            fix=res.prescription,
            requires=res.findings[0].requires if res.findings else "",
            note=f"no backend configured (chain: {' -> '.join(res.chain)})",
            **common,
        )
    # Something IS configured/installed but won't serve: name the most
    # specific failure in chain order.
    status = health.ERROR
    fix = res.prescription
    detail = ""
    failed: Optional[backends.BackendFinding] = None
    for wanted in _SPECIFIC_FAILURES:
        failed = next((f for f in res.findings if f.status == wanted), None)
        if failed is not None:
            status = wanted
            fix = failed.prescription or res.prescription
            detail = failed.detail
            break
    # Mirror the OK/WARN branches: the requirement named is the FAILED
    # backend's, not chain[0]'s (which may be a different, merely-missing
    # backend when the failure came from later in the chain).
    return _record(status=status, fix=fix, detail=detail,
                   requires=failed.requires if failed
                   else (res.findings[0].requires if res.findings else ""),
                   **common)


# ---------------------------------------------------------------------------
# Single-backend sources
# ---------------------------------------------------------------------------

def _sc_fix() -> str:
    return _fix_text(prescriptions.get("scrapecreators", "key_missing"))


def _treg_fix() -> str:
    return _fix_text(prescriptions.get("treg", "key_missing"))


def _sc_key_detail(config: Dict[str, Any]) -> str:
    """How the ScrapeCreators lane is keyed: the user's key or the API key proxy."""
    if proxy.is_sentinel(config.get("SCRAPECREATORS_API_KEY")):
        return "ScrapeCreators via API key"
    return "SCRAPECREATORS_API_KEY present"


def _sc_gated_record(config: Dict[str, Any], purpose: str) -> Dict[str, Any]:
    if config.get("SCRAPECREATORS_API_KEY"):
        return _record(status=health.OK, requires="SCRAPECREATORS_API_KEY",
                       detail=f"{_sc_key_detail(config)} ({purpose})")
    if purpose in ("tiktok", "instagram") and env.is_shortform_oss_available(config, purpose):
        return _record(
            status=health.OK,
            requires="yt-dlp + web discovery (SearXNG/Serper/Exa/Brave/keyless floor/host search)",
            detail=_shortform_keyless_detail(config, purpose),
        )
    return _record(status="unconfigured", requires="SCRAPECREATORS_API_KEY",
                   fix=_sc_fix())


def _shortform_keyless_detail(config: Dict[str, Any], purpose: str) -> str:
    """Which discovery sources the keyless lane has, and how much to expect.

    Exa serves no Instagram posts, so its key is not listed there.
    """
    armed = ", ".join(env.shortform_discovery_sources(config, purpose))
    if purpose == "instagram":
        return (
            f"keyless lane armed via {armed}; best effort, low recall (public pages, "
            "no views or comments); ScrapeCreators key absent"
        )
    comments = ("top comments from the public endpoint" if env.is_tiktok_public_comments_on(config)
                else "comments off")
    return (f"keyless lane armed via {armed}; {comments}; finds videos through "
            "creators, not keyword search; ScrapeCreators key absent")


def _sc_optin_record(config: Dict[str, Any], source: str, purpose: str) -> Dict[str, Any]:
    """SC-gated source that ALSO requires an INCLUDE_SOURCES opt-in to run.

    Unlike ``_sc_gated_record`` (used by the on-by-default TikTok/Instagram),
    a key alone is not enough here: the pipeline only fires this source when it
    is in INCLUDE_SOURCES. Reporting a bare key as Ready is the Threads
    false-Ready bug - this mirrors ``_linkedin_record``'s correct gating so
    doctor and the pipeline cannot disagree.
    """
    requires = f"SCRAPECREATORS_API_KEY + INCLUDE_SOURCES={source}"
    if not config.get("SCRAPECREATORS_API_KEY"):
        return _record(status="unconfigured", requires=requires, fix=_sc_fix())
    if source in env.include_sources(config):
        return _record(status=health.OK, requires=requires,
                       detail=f"{_sc_key_detail(config)} ({purpose})")
    return _record(
        status="opt-in", requires=requires,
        fix=f"add {source} to INCLUDE_SOURCES (or request it via --search {source})",
        note="key present; opt-in, never auto-activates",
    )


def _reddit_record(config):
    return _chained_record("reddit", config)


# Official-path wording. The bearer path is never described as
# parity with the connector lane.
X_BEARER_CAVEAT = x_api.BEARER_COVERAGE_NOTE
X_CONNECTOR_NOTE = "will use: built-in X tools or X connector (host-fetched at run time)"
X_CONNECTOR_ARMED = "host X lane armed (built-in X tools or X connector)"


def _x_will_use_note(record: Dict[str, Any], policy: env.XPolicy) -> str:
    """The will-use line for a predicted X backend, shaped by the policy.

    On an official-only host a pinned backend renders as ``will use: <name>
    (pinned)`` and nothing else names it (the pin variable is not
    advertised). Off it the backends summary is kept verbatim.
    The bearer prediction carries the about-a-week caveat on every host.
    """
    name = record["active_backend"]
    if policy.official_only:
        qualifiers: List[str] = []
        if record.get("pinned"):
            qualifiers.append("pinned")
        if name == "xapi":
            qualifiers.append(X_BEARER_CAVEAT)
        return f"will use: {name}" + (f" ({'; '.join(qualifiers)})" if qualifiers else "")
    note = record.get("note") or f"will use: {name}"
    if name == "xapi":
        if note.endswith(")"):
            return f"{note[:-1]}; {X_BEARER_CAVEAT})"
        return f"{note} ({X_BEARER_CAVEAT})"
    return note


def _x_record(config):
    record = _chained_record("x", config)
    policy = env.x_policy(config)
    if policy.official_only and not record.get("pinned"):
        # The pin is documented in CONFIGURATION.md only; doctor never
        # advertises the knob on an official-only host.
        record["pin_var"] = None
    if record.get("active_backend"):
        record["note"] = _x_will_use_note(record, policy)
        return record
    # The declared X connector lane serves X when no engine backend is
    # predicted (the same precedence as diagnose.x_backend). Host-independent:
    # the envelope is accepted anywhere.
    if env.x_host_lane_declared(config):
        record["status"] = health.OK
        record["tier"] = TIER_BY_STATUS[health.OK]
        record["active_backend"] = "connector"
        record["note"] = X_CONNECTOR_NOTE
        record["detail"] = ""
        record["fix"] = ""
        return record
    # Diagnose/doctor load config in plan_only mode, so browser cookies are not
    # extracted and every X backend reads as statically missing -> unconfigured.
    # But if bird is installed and FROM_BROWSER will authenticate X at run time,
    # a normal run serves X fine (this is how the reporting user pulled 29 posts
    # while doctor said "Off"). Reuse the existing shared predicate so doctor and
    # diagnose cannot drift. It reads no cookie *values*, so it confirms a run
    # will *attempt* browser auth, not that the session is currently valid -
    # keep the note honest and point at the verified key-backed path.
    #
    # Policy-gated: on an official-only host no run-time cookie source
    # exists unless bird is pinned, and then the note names only the pin.
    #
    # This check MUST come before grok normalization: a pending bird path or
    # a recorded setup denial takes precedence over an unused grok store.
    # Handle both "unconfigured" (all backends missing) and "error" (grok present
    # but opt-in, no auto-chain backend usable) when pending bird applies.
    #
    # HOWEVER: pending bird must NOT replace a record that has a configured
    # auto-chain backend in ERROR/DEGRADED/BROKEN/TIMEOUT. Same rule as the
    # grok normalizer: only upgrade when no auto backend is configured-but-broken.
    pin = env.x_backend_pin(config)
    auto_chain_names = set(env.x_auto_chain(config))
    all_auto_missing = all(
        b.get("status") == health.MISSING
        for b in record.get("backends", []) if b.get("name") in auto_chain_names
    )
    bird_finding = next(
        (b for b in record.get("backends", []) if b.get("name") == "bird"),
        None,
    )
    pinned_bird_missing = bool(
        record.get("pinned")
        and pin == "bird"
        and bird_finding is not None
        and bird_finding.get("status") == health.MISSING
    )
    can_apply_browser_auth = (
        (not record.get("pinned") and all_auto_missing) or pinned_bird_missing
    )
    pending_bird = policy.cookie_discovery and env.x_pending_browser_auth(
        config, local_only=True
    )
    reported_denials = set((config.get("LAST30DAYS_X_COOKIE_ACCESS_DENIED") or "").split(","))
    known_browsers = set(env.COOKIE_BROWSER_NAMES)
    if (
        policy.cookie_discovery
        and str(config.get("BROWSER_CONSENT") or "").lower() in {"1", "true", "yes", "on"}
        and str(config.get("FROM_BROWSER") or "").strip().lower() != "off"
    ):
        denied_browsers = sorted(reported_denials & known_browsers)
    else:
        denied_browsers = []
    if denied_browsers and record.get("pinned") and pin != "bird":
        observation = (
            "Last setup: permission denied reading X cookies from "
            f"{', '.join(denied_browsers)}; current access not checked"
        )
        record["note"] = f"{record['note']}; {observation}" if record["note"] else observation
        return record
    if (pending_bird or denied_browsers) and record["status"] in (
        "unconfigured", health.ERROR, health.MISSING,
    ):
        # Apply pending-bird / browser-cookie denial only when unpinned with all
        # auto-chain backends missing, or when pinned specifically to bird and
        # bird's only gap is missing static cookies.
        if can_apply_browser_auth:
            if denied_browsers:
                record["status"] = health.ERROR
                record["tier"] = TIER_BY_STATUS[health.ERROR]
                record["note"] = (
                    "Last setup: permission denied reading X cookies from "
                    f"{', '.join(denied_browsers)}; current access not checked"
                )
                record["fix"] = env.X_COOKIE_ACCESS_FIX
                return record
            node = health.probe_dependency("node")
            if node.status != health.OK:
                node_status = (
                    node.status if node.status in TIER_BY_STATUS else health.ERROR
                )
                record["status"] = node_status
                record["tier"] = TIER_BY_STATUS[node_status]
                record["detail"] = node.detail
                record["fix"] = node.prescription
                record["requires"] = (
                    bird_finding.get("requires")
                    if bird_finding is not None and bird_finding.get("requires")
                    else "X browser cookies (AUTH_TOKEN/CT0) + node"
                )
                record["note"] = ""
                if bird_finding is not None:
                    bird_finding["status"] = node_status
                    bird_finding["detail"] = node.detail
                    bird_finding["fix"] = node.prescription
                return record
            record["status"] = health.OK
            record["tier"] = TIER_BY_STATUS[health.OK]
            record["detail"] = ""
            if policy.official_only:
                record["note"] = "will use: bird (pinned)"
            elif record.get("pinned"):
                record["note"] = (
                    f"will use: bird (pinned via {env.X_BACKEND_PIN_VAR}; "
                    "browser cookies; session not verified until a run)"
                )
            else:
                record["note"] = (
                    "will use: bird (browser cookies; session not verified until a run "
                    "- add XAI_API_KEY for a verified, cookie-free path)"
                )
            record["fix"] = ""
            return record
    # PATH presence explains an unconfigured sidecar; it does not authorize it.
    # Refusals, backend pins and configured failures retain their own diagnosis.
    if (
        not policy.official_only
        and not record.get("pinned")
        and all_auto_missing
        and record["status"] in ("unconfigured", health.ERROR)
        and not env.cookie_access_denied(config)
        and str(config.get("AGENTCOOKIE") or env.read_secret_env("AGENTCOOKIE") or "").strip().lower() != "off"
    ):
        from . import agentcookie

        if (
            agentcookie.is_disabled(config)
            and env.x_extras_enabled(config)
            and shutil.which(agentcookie.AGENTCOOKIE_BIN)
        ):
            record["status"] = "opt-in"
            record["tier"] = TIER_OFF
            record["note"] = "agentcookie is on PATH; sidecar cookie access is not enabled"
            record["fix"] = "set AGENTCOOKIE=on to allow sidecar X cookie reads"
            return record
    #
    # Grok is opt-in only: a leftover ~/.grok/auth.json must never steal the X
    # lane. The grok backend appears in the chain findings (for visibility) but
    # is never auto-selected. Doctor reports it as "available, unused - pin
    # LAST30DAYS_X_BACKEND=grok to enable" rather than "will use: grok".
    #
    # Policy-gated: on an official-only host the CLI is not probed
    # unless pinned and is never offered, so this branch does not run there
    # (no "pin LAST30DAYS_X_BACKEND=grok" note on a Grok Bot host).
    #
    # R3/R8: When no auto-chain backend is CONFIGURED (all MISSING) but grok has
    # any non-MISSING status, X is unconfigured/skipped - NOT broken/auth-failed.
    # The tier must be "off" (unconfigured), not "error" (NOT WORKING).
    #
    # HOWEVER: if an auto-chain backend IS configured but broken (ERROR/DEGRADED),
    # do NOT normalize to unconfigured. Keep that backend's error and repair
    # guidance. Unused grok must not swallow a genuine auto-chain failure.
    #
    # Do NOT apply this normalization when pending browser auth would make bird
    # usable — check pending_bird first (handled above via early return).
    if (
        not policy.official_only
        and record["tier"] == TIER_ERROR
        and not record.get("pinned")
        and record.get("active_backend") is None
        and not pending_bird
    ):
        backends_list = record.get("backends", [])
        # Only normalize if ALL auto-chain backends are MISSING (not configured).
        # If any auto backend is ERROR/DEGRADED/BROKEN/TIMEOUT, keep that error.
        if not all_auto_missing:
            # An auto-chain backend is configured but broken — do NOT normalize.
            # Keep the original error and its repair guidance.
            return record
        grok_finding = next(
            (b for b in backends_list if b.get("name") == "grok"),
            None,
        )
        # A probe that raised is an unavailable check, not a broken credential store.
        if (
            grok_finding
            and grok_finding.get("status") == health.ERROR
            and str(grok_finding.get("detail") or "").startswith("probe failed:")
        ):
            xapi_ok = any(
                b.get("name") == "xapi" and b.get("status") in (health.OK, health.DEGRADED)
                for b in backends_list
            )
            record["status"], record["tier"] = "unconfigured", TIER_OFF
            record["note"] = "X unconfigured; grok CLI availability could not be checked"
            if xapi_ok:
                record["note"] += "; pin LAST30DAYS_X_BACKEND=xapi to enable the X API backend"
                record["fix"] = ""
            else:
                record["fix"] = _fix_text(prescriptions.for_x(config, "cookies_missing"))
            return record
        if grok_finding and grok_finding.get("status") in (
            health.OK,
            health.DEGRADED,
            health.ERROR,
        ):
            record["status"] = "unconfigured"
            record["tier"] = TIER_OFF
            if grok_finding.get("status") == health.ERROR:
                record["note"] = (
                    "X unconfigured; grok CLI store is broken but unused (opt-in only) — "
                    "pin LAST30DAYS_X_BACKEND=grok to enable, then fix the store"
                )
            else:
                record["note"] = (
                    "X unconfigured; grok CLI available but opt-in only — "
                    "pin LAST30DAYS_X_BACKEND=grok to enable"
                )
            record["fix"] = ""
            return record
        xapi_finding = next(
            (b for b in backends_list if b.get("name") == "xapi"),
            None,
        )
        if xapi_finding and xapi_finding.get("status") in (health.OK, health.DEGRADED):
            # Same shape as the grok note: a configured opt-in backend is not
            # a broken X, it is an unconfigured X with a one-line enable.
            record["status"] = "unconfigured"
            record["tier"] = TIER_OFF
            record["note"] = (
                "X unconfigured; X_BEARER_TOKEN is set but the X API backend is opt-in "
                "on this host — pin LAST30DAYS_X_BACKEND=xapi to enable"
            )
            record["fix"] = ""
            return record
    if policy.official_only and record.get("pinned") and not record.get("active_backend"):
        if pin in ("bird", "grok") and not record.get("note"):
            state_label = (
                "is not configured" if record["status"] == health.MISSING else "is unavailable"
            )
            record["note"] = f"pinned backend {pin} {state_label}"
            record["detail"] = ""
    return record


def _youtube_record(config):
    record = _chained_record("youtube", config)
    if record["status"] != health.OK:
        return record
    notes: List[str] = []
    # No transcription-key advice here: the caption-free transcription module
    # (lib/transcribe.py) is not called by any source yet, so a GROQ_API_KEY or
    # OPENAI_API_KEY would change nothing.
    # Comment *text* is free via yt-dlp, so this caveat only fires when yt-dlp
    # is absent and the legacy ScrapeCreators path is the only one left. Never
    # prescribe a paid key for something the installed toolchain already does.
    # An explicit EXCLUDE_SOURCES=youtube_comments opt-out needs no setup.
    if not env.is_youtube_comments_available(config) and not _is_excluded(
        "youtube_comments", env.exclude_sources(config)
    ):
        notes.append(
            "comment text needs yt-dlp (free) or a ScrapeCreators key "
            "+ youtube_comments opt-in"
        )
        # Actionable fix for the comment-text caveat.
        if not record["fix"]:
            if not config.get("SCRAPECREATORS_API_KEY"):
                record["fix"] = _sc_fix()
            else:
                record["fix"] = (
                    "add youtube_comments to INCLUDE_SOURCES in "
                    "~/.config/last30days/.env to enable YouTube comment text"
                )
    if notes:
        joined = "; ".join(notes)
        record["note"] = (record["note"] + "; " + joined) if record["note"] else joined
    return record


def _podcasts_record(config):
    """Long-form YouTube podcast search (strictly yt-dlp, no ScrapeCreators fallback)."""
    from . import youtube_yt

    requires = "yt-dlp on the agent-subprocess PATH (or LAST30DAYS_YOUTUBE_SSH_HOST)"
    raw_ssh = (config or {}).get("LAST30DAYS_YOUTUBE_SSH_HOST")
    with youtube_yt.ssh_host_scope(raw_ssh):
        ssh_host = youtube_yt._ytdlp_ssh_host()
    if ssh_host:
        return _record(
            status=health.OK,
            detail=f"via SSH host {ssh_host}",
            requires=requires,
            note="long-form YouTube podcast search via remote yt-dlp",
        )
    probe = health.probe_dependency("yt-dlp")
    if probe.ok:
        if probe.outdated:
            entry = prescriptions.get("podcasts", "ytdlp_stale")
            return _record(
                status=health.DEGRADED,
                fix=probe.prescription or _fix_text(entry),
                detail=probe.detail,
                requires=requires,
                note="yt-dlp is stale; upgrade it so podcast transcripts keep working",
            )
        return _record(status=health.OK, detail=probe.detail, requires=requires)
    if probe.status == health.MISSING:
        entry = prescriptions.get("podcasts", "ytdlp_missing")
        fix = _fix_text(entry) if entry else probe.prescription
        if not probe.off_path:
            return _record(
                status="unconfigured",
                fix=fix,
                detail=probe.detail,
                requires=requires,
                note="requires yt-dlp (no ScrapeCreators fallback)",
            )
        return _record(status=probe.status, fix=fix, detail=probe.detail, requires=requires)
    entry = prescriptions.get("podcasts", "ytdlp_broken")
    fix = _fix_text(entry) if entry else probe.prescription
    return _record(status=probe.status, fix=fix, detail=probe.detail, requires=requires)


def _web_record(config):
    return _chained_record("web", config)


def _hackernews_record(config):
    return _record(status=health.OK, requires="none (free Algolia API)")


def _devto_record(config):
    requires = "none (public Forem API)"
    if "devto" in env.include_sources(config):
        return _record(status=health.OK, requires=requires)
    return _record(
        status="opt-in", requires=requires,
        fix="add devto to INCLUDE_SOURCES (or request it via --search devto)",
        note="off by default; --devto-tags activates it for a run",
    )


def _v2ex_record(config):
    requires = "none (public SOV2EX search and V2EX API)"
    if "v2ex" in env.include_sources(config):
        return _record(status=health.OK, requires=requires)
    return _record(
        status="opt-in", requires=requires,
        fix="add v2ex to INCLUDE_SOURCES (or request it via --search v2ex)",
        note="off by default",
    )


def _juejin_record(config):
    requires = "none (public Juejin web API)"
    if "juejin" in env.include_sources(config):
        return _record(status=health.OK, requires=requires)
    return _record(
        status="opt-in", requires=requires,
        fix="add juejin to INCLUDE_SOURCES (or request it via --search juejin)",
        note="off by default",
    )


def _polymarket_record(config):
    return _record(status=health.OK, requires="none (public API)")


def _github_record(config):
    authed = bool(config.get("GITHUB_TOKEN") or env.read_secret_env("GITHUB_TOKEN") or shutil.which("gh"))
    detail = (
        "authenticated tier (GITHUB_TOKEN or gh CLI)"
        if authed
        else "unauthenticated REST tier (lower rate limits; GITHUB_TOKEN or gh raises them)"
    )
    return _record(status=health.OK, detail=detail,
                   requires="none (GITHUB_TOKEN or gh CLI optional)")


def _digg_record(config):
    probe = health.probe_dependency("digg-pp-cli")
    requires = "digg-pp-cli on the agent-subprocess PATH"
    if probe.ok:
        if probe.outdated:
            # Below the oldest release the engine can call, so its searches
            # fail: degraded, with the pinned upgrade as the fix. The detail
            # names both versions.
            return _record(
                status=health.DEGRADED, fix=probe.prescription,
                note="digg-pp-cli is older than the engine can call; upgrade it",
                detail=probe.detail, requires=requires,
            )
        if digg.cli_searches_all_topics() is not False:
            # Current, or its help could not be read: nothing known to fix.
            return _record(status=health.OK, detail=probe.detail, requires=requires)
        # An older CLI still answers, on AI and tech only, so the source
        # stays ok and carries the upgrade as its fix.
        outdated = prescriptions.get("digg", "pp_cli_outdated")
        return _record(
            status=health.OK, fix=_fix_text(outdated), note=outdated.cause,
            detail=probe.detail, requires=requires,
        )
    entry = prescriptions.for_dependency_probe(probe)
    fix = _fix_text(entry) if entry else probe.prescription
    if probe.status == health.MISSING and not probe.off_path:
        # Never installed: an optional source that simply isn't enabled.
        return _record(status="opt-in", fix=fix, detail=probe.detail, requires=requires)
    # Installed but off-PATH, broken, or timing out: configured-but-broken.
    return _record(status=probe.status, fix=fix, detail=probe.detail, requires=requires)


def _cli_gated_record(config, cli_name: str, purpose: str):
    """A source gated purely on a keyless downloaded CLI (mirrors _digg_record).

    ok -> installed and functional, with upgrade guidance if limited;
    opt-in -> never installed; failing status -> off-PATH, broken, or timing out.
    """
    probe = health.probe_dependency(cli_name)
    requires = f"{cli_name} on the agent-subprocess PATH"
    if probe.ok:
        if probe.outdated:
            return _record(
                status=health.OK, fix=probe.prescription, note=probe.detail,
                detail=probe.detail, requires=requires,
            )
        return _record(status=health.OK, detail=probe.detail, requires=requires)
    entry = prescriptions.for_dependency_probe(probe)
    fix = _fix_text(entry) if entry else probe.prescription
    if probe.status == health.MISSING and not probe.off_path:
        return _record(status="opt-in", fix=fix, detail=probe.detail, requires=requires)
    return _record(status=probe.status, fix=fix, detail=probe.detail, requires=requires)


def _techmeme_record(config):
    return _cli_gated_record(config, "techmeme-pp-cli", "techmeme")


def _news_rss_record(config):
    return _cli_gated_record(config, "news-rss-pp-cli", "news_rss")


def _arxiv_record(config):
    return _cli_gated_record(config, "arxiv-pp-cli", "arxiv")


def _yahoo_finance_record(config):
    """The share-price line. Unlike a search source it runs only for a topic
    that resolves to a listed company, so a working install records nothing on
    most runs; the note says so, so that quiet is not read as a fault."""
    record = _cli_gated_record(config, "yahoo-finance-pp-cli", "yahoo_finance")
    if record["status"] == health.OK:
        record["note"] = (
            "share-price line for topics that resolve to a listed company; "
            "no price line on other topics is expected"
        )
    return record


def _trustpilot_record(config):
    """Installed is not the same as able to run: the lane needs opt-in
    (INCLUDE_SOURCES=trustpilot) AND a browser session that lasts four
    minutes, or a cached company record."""
    requires = "trustpilot-pp-cli on the agent-subprocess PATH + INCLUDE_SOURCES=trustpilot"
    record = _cli_gated_record(config, "trustpilot-pp-cli", "trustpilot")
    record["requires"] = requires
    if record["status"] != health.OK:
        return record
    if "trustpilot" not in env.include_sources(config):
        return _record(
            status="opt-in",
            requires=requires,
            detail=record["detail"],
            fix="add trustpilot to INCLUDE_SOURCES (or request it via --search trustpilot)",
            note="CLI installed; opt-in, never auto-activates",
        )
    if not trustpilot._harvest_allowed(config):
        return _record(
            status="excluded",
            requires=requires,
            detail=record["detail"],
            fix=f"unset {trustpilot.NO_BROWSER_ENV} (or set it to 0) to allow Trustpilot",
            note=(
                f"disabled by {trustpilot.NO_BROWSER_ENV}; research runs skip "
                "Trustpilot even with a fresh browser session"
            ),
        )
    state = trustpilot.can_run_now(config)
    if state["session_fresh"]:
        record["note"] = "browser session is fresh; can run now"
    elif state["cached_companies"]:
        count = state["cached_companies"]
        record["note"] = (
            f"no fresh browser session; {count} cached company "
            f"record{'s' if count != 1 else ''} can be read"
        )
    else:
        record["status"] = health.DEGRADED
        record["tier"] = TIER_BY_STATUS[health.DEGRADED]
        record["fix"] = (
            "run `trustpilot-pp-cli auth login` for a fresh browser session (~3 minutes)"
        )
        record["note"] = (
            "cannot run now: no fresh browser session and no cached company record "
            "(a research run never opens a browser; `trustpilot-pp-cli auth login` "
            "gives a session for about 3 minutes)"
        )
    return record


def _amazon_on_treg(config) -> bool:
    """True when treg, not the Bright Data CLI, serves Amazon this setup."""
    try:
        return amazon.backend(config) == amazon.TREG
    except Exception:
        return False


def _amazon_on_bright_data(config) -> bool:
    try:
        return amazon.backend(config) == amazon.BRIGHTDATA
    except Exception:
        return False


def _cli_not_needed(source: str, config) -> bool:
    """A CLI dependency a source does not use with its active backend.

    Amazon on treg needs no brightdata binary, so its missing CLI is neither
    a required-CLI record nor a probe that would read the source as broken.
    That holds too while treg waits only on consent.
    """
    if source != "amazon":
        return False
    if _amazon_on_treg(config):
        return True
    return amazon.treg_capable(config) and not _amazon_on_bright_data(config)


def _treg_gate_reason(config) -> str:
    """Why a present treg key keeps v4.10.0 opt-in behavior, or "" when the
    disclosure is accepted (or there is no treg key)."""
    if not treg.is_available(config) or treg.is_accepted(config):
        return ""
    if treg.disclosure(config) == treg.DISCLOSURE_DECLINED:
        return f"treg disclosure declined, so treg defaults stay off (`{prescriptions.TREG_ACCEPT_CLI}` turns them on)"
    return f"treg disclosure not yet answered, so treg defaults stay off until it is accepted (`{prescriptions.TREG_ACCEPT_CLI}`)"


def _with_treg_reason(note: str, config) -> str:
    reason = _treg_gate_reason(config)
    return f"{note}; {reason}" if reason else note


def _treg_out_of_balance(record: Dict[str, Any], *, degrade: bool = True) -> Dict[str, Any]:
    """Mark a treg-served lane off when the last treg answer was a 402.

    The marker is written by the treg client on a 402 and removed after the
    next call treg answers, so this reflects the last run, not a guess.
    """
    at = treg.out_of_balance()
    if not at:
        return record
    reason = f"out of treg balance (last treg call answered 402 payment required, {at})"
    record["note"] = f"{record['note']}; {reason}" if record.get("note") else reason
    if degrade and record.get("status") == health.OK:
        record["status"] = health.DEGRADED
        record["tier"] = TIER_BY_STATUS[health.DEGRADED]
        record["fix"] = "add treg balance; this clears after the next treg call succeeds"
    return record


def _amazon_record(config):
    """Amazon buyer signals: backend-gated AND opt-in-gated.

    Unlike the other CLI-gated sources, a present binary is not enough --
    the Bright Data CLI owns its own login, AND pipeline.available_sources()
    requires INCLUDE_SOURCES=amazon (or --search amazon). Without the CLI,
    TREG_API_KEY serves the amazon.com storefront. Report those states
    separately so doctor and the pipeline agree.
    """
    if amazon.treg_capable(config) and not amazon.treg_consented(config) and not _amazon_on_bright_data(config):
        # A treg key alone is no consent to spend it on Amazon: --diagnose
        # reports no amazon_backend until the disclosure is accepted.
        return _record(
            status="opt-in",
            fix=f"`{prescriptions.TREG_ACCEPT_CLI}` (or add amazon to INCLUDE_SOURCES)",
            note=_with_treg_reason(
                "treg key set; Amazon on treg runs only with the treg disclosure "
                "accepted or INCLUDE_SOURCES=amazon", config,
            ),
            detail="treg would serve Amazon (amazon.com); the brightdata CLI is not needed",
            requires="TREG_API_KEY (amazon.com storefront) + TREG_DISCLOSURE=accepted or INCLUDE_SOURCES=amazon",
        )
    if _amazon_on_treg(config):
        requires = "TREG_API_KEY (amazon.com storefront) + INCLUDE_SOURCES=amazon"
        detail = "treg serves Amazon (TREG_API_KEY set); the brightdata CLI is not needed"
        if treg.is_accepted(config):
            return _treg_out_of_balance(_record(
                status=health.OK, active_backend=amazon.TREG, detail=detail,
                requires="TREG_API_KEY (amazon.com storefront) + TREG_DISCLOSURE=accepted",
                note=(
                    "will use: treg; the host passes --search amazon for product "
                    "topics, and on a person run only for a consumer-products "
                    "employer's product line"
                ),
            ))
        # Not accepted, so amazon is in INCLUDE_SOURCES (amazon.backend
        # serves treg only with one of the two).
        return _treg_out_of_balance(_record(
            status=health.OK, active_backend=amazon.TREG, detail=detail, requires=requires,
        ))
    record = _amazon_brightdata_record(config)
    if amazon.treg_capable(config) and not amazon.treg_consented(config):
        record["note"] = _with_treg_reason(record.get("note") or "", config).lstrip("; ")
    reason = amazon.treg_unavailable_reason(config)
    if reason:
        record["note"] = f"{record['note']}; {reason}" if record.get("note") else reason
    elif not amazon.backend(config) and amazon.treg_supports_domain(amazon.configured_domain(config)):
        record["fix"] = f"{record['fix']}; or {_treg_fix()}"
    return record


def _amazon_brightdata_record(config):
    probe = health.probe_dependency(brightdata.CLI_BIN)
    requires = f"{brightdata.CLI_BIN} on the agent-subprocess PATH, logged in + INCLUDE_SOURCES=amazon"
    if probe.ok:
        if not brightdata.has_credentials(config):
            return _record(
                status="unconfigured",
                fix="run `brightdata login` to activate the amazon source",
                detail="brightdata is installed but has no credentials",
                requires=requires,
            )
        if "amazon" in env.include_sources(config):
            return _record(status=health.OK, detail=probe.detail, requires=requires)
        return _record(
            status="opt-in",
            fix="add amazon to INCLUDE_SOURCES (or request it via --search amazon)",
            note="brightdata CLI installed and logged in; opt-in, never auto-activates",
            detail=probe.detail,
            requires=requires,
        )
    entry = prescriptions.for_dependency_probe(probe)
    fix = _fix_text(entry) if entry else probe.prescription
    if probe.status == health.MISSING and not probe.off_path:
        return _record(
            status="opt-in",
            fix="npm i -g @brightdata/cli && brightdata login",
            detail=probe.detail,
            requires=requires,
        )
    return _record(status=probe.status, fix=fix, detail=probe.detail, requires=requires)


def _tiktok_record(config):
    return _sc_gated_record(config, "tiktok")


def _instagram_record(config):
    return _sc_gated_record(config, "instagram")


def _threads_record(config):
    # Threads needs the key AND an INCLUDE_SOURCES=threads opt-in to run, so it
    # is opt-in-gated (not on-by-default like TikTok/Instagram).
    return _sc_optin_record(config, "threads", "threads")


def _telegram_record(config):
    # Telegram needs the key AND an INCLUDE_SOURCES=telegram opt-in AND a
    # channel list (TELEGRAM_SOURCES). Without named channels there is no
    # discovery endpoint to call.
    requires = "SCRAPECREATORS_API_KEY + INCLUDE_SOURCES=telegram + TELEGRAM_SOURCES"
    if not config.get("SCRAPECREATORS_API_KEY"):
        return _record(status="unconfigured", requires=requires, fix=_sc_fix())
    from . import telegram
    channels = telegram._get_channel_sources(config)
    if "telegram" in env.include_sources(config):
        if channels:
            return _record(
                status=health.OK,
                requires=requires,
                detail=f"{_sc_key_detail(config)}, {len(channels)} channel(s) configured",
            )
        return _record(
            status="unconfigured",
            requires=requires,
            fix="set TELEGRAM_SOURCES to a comma-separated list of public channel handles",
            note="key present and opt-in active, but no channels configured",
        )
    return _record(
        status="opt-in",
        requires=requires,
        fix="add telegram to INCLUDE_SOURCES and set TELEGRAM_SOURCES to channel handles",
        note="key present; opt-in only, channels required",
    )


def _bluesky_record(config):
    if env.is_bluesky_available(config):
        return _record(status=health.OK, requires="BSKY_HANDLE + BSKY_APP_PASSWORD")
    return _record(
        status="unconfigured",
        requires="BSKY_HANDLE + BSKY_APP_PASSWORD",
        fix=_fix_text(prescriptions.get("bluesky", "app_password_missing")),
    )


def _truthsocial_record(config):
    if env.is_truthsocial_available(config):
        return _record(status=health.OK, requires="TRUTHSOCIAL_TOKEN")
    return _record(
        status="unconfigured",
        requires="TRUTHSOCIAL_TOKEN",
        fix=_fix_text(prescriptions.get("truthsocial", "token_missing")),
    )


def _perplexity_record(config):
    requires = (
        "PERPLEXITY_API_KEY or OPENROUTER_API_KEY + "
        "INCLUDE_SOURCES=perplexity"
    )
    has_direct_key = bool(config.get("PERPLEXITY_API_KEY"))
    has_openrouter_key = bool(config.get("OPENROUTER_API_KEY"))
    has_key = has_direct_key or has_openrouter_key
    include = env.include_sources(config)
    if not has_key:
        return _record(
            status="unconfigured", requires=requires,
            fix=(
                "set PERPLEXITY_API_KEY or OPENROUTER_API_KEY in "
                "~/.config/last30days/.env, then add perplexity to INCLUDE_SOURCES"
            ),
        )
    if "perplexity" in include:
        return _record(
            status=health.OK,
            requires=requires,
            note=(
                "direct Agent/Search APIs"
                if has_direct_key
                else "OpenRouter Sonar compatibility fallback"
            ),
        )
    return _record(
        status="opt-in", requires=requires,
        fix="add perplexity to INCLUDE_SOURCES (or request it via --search perplexity)",
        note="key present; source runs only when opted in",
    )


def _meta_ads_record(config):
    return _sc_optin_record(config, "meta_ads", "Meta Ad Library")


def _linkedin_record(config):
    requires = "SCRAPECREATORS_API_KEY + INCLUDE_SOURCES=linkedin"
    if treg.is_accepted(config):
        # An accepted treg disclosure makes LinkedIn default-on. A personal
        # ScrapeCreators key still serves the topic search; the hosted proxy
        # does not (the same choice the run makes).
        if linkedin.search_backend(config) == linkedin.SCRAPECREATORS:
            return _record(
                status=health.OK, active_backend=linkedin.SCRAPECREATORS,
                requires="SCRAPECREATORS_API_KEY or TREG_API_KEY + TREG_DISCLOSURE=accepted",
                note=(
                    "will use: ScrapeCreators (runs by default: treg disclosure accepted; "
                    "LinkedIn search uses ScrapeCreators when you have that key)"
                ),
            )
        return _treg_out_of_balance(_record(
            status=health.OK, active_backend=linkedin.TREG,
            requires="TREG_API_KEY + TREG_DISCLOSURE=accepted",
            note="will use: treg (runs by default: treg disclosure accepted)",
        ))
    if not config.get("SCRAPECREATORS_API_KEY"):
        if not treg.is_available(config):
            return _record(
                status="unconfigured", requires=requires, fix=f"{_sc_fix()}; or {_treg_fix()}",
            )
        # The pipeline runs LinkedIn on treg when only TREG_API_KEY is set.
        requires = "TREG_API_KEY + INCLUDE_SOURCES=linkedin"
        if "linkedin" in env.include_sources(config):
            return _treg_out_of_balance(_record(
                status=health.OK, requires=requires, active_backend=amazon.TREG,
                note="will use: treg (no ScrapeCreators key set)",
            ))
        return _record(
            status="opt-in", requires=requires, active_backend=amazon.TREG,
            fix="add linkedin to INCLUDE_SOURCES (or request it via --search linkedin)",
            note=_with_treg_reason("treg key present; power-user opt-in, never auto-activates", config),
        )
    if "linkedin" in env.include_sources(config):
        return _record(status=health.OK, requires=requires)
    return _record(
        status="opt-in", requires=requires,
        fix="add linkedin to INCLUDE_SOURCES (or request it via --search linkedin)",
        note=_with_treg_reason("key present; power-user opt-in, never auto-activates", config),
    )


def _deepline_record(config):
    """Person-run lanes (LinkedIn profile and posts, name lookup).

    Deepline or treg covers them. Uses the run's own availability checks, so
    doctor and a person run agree.
    """
    requires = "DEEPLINE_API_KEY or TREG_API_KEY; used by person runs only"
    has_deepline = deepline.is_available(config)
    has_treg = treg.is_available(config)
    if "linkedin" in env.exclude_sources(config):
        tokens = ", ".join(env.excluded_source_tokens("linkedin", config) or ["linkedin"])
        return _record(
            status="excluded", requires=requires,
            fix="remove linkedin from EXCLUDE_SOURCES to re-enable",
            note=(
                f"excluded via EXCLUDE_SOURCES ({tokens}); no LinkedIn person read "
                "runs on any backend (treg, Deepline, ScrapeCreators)"
            ),
        )
    if not has_deepline and not has_treg:
        return _record(
            status="unconfigured", requires=requires,
            fix=(
                "to read LinkedIn profiles and posts in person runs, set DEEPLINE_API_KEY; "
                f"or {_treg_fix()}"
            ),
        )
    accepted = treg.is_accepted(config)
    if has_deepline and has_treg:
        backend = "deepline"
        note = (
            "deepline and treg keys present; treg reads the person's posts first, "
            "Deepline keeps the name lookup; paid calls run only for a person run"
        )
    elif has_treg:
        backend = amazon.TREG
        if accepted:
            note = (
                "will use: treg (treg disclosure accepted); reads profiles and posts "
                "with no LinkedIn opt-in, and looks a profile up only with an "
                "employer or work email; paid calls run only for a person run"
            )
        else:
            note = (
                "treg key present; reads profiles and posts when LinkedIn is opted in "
                "or a URL is supplied, and looks a profile up only with an employer "
                "or work email; paid calls run only for a person run"
            )
    else:
        backend = "deepline"
        note = "deepline key present; paid calls run only for a person run"
    record = _record(
        status=health.OK, requires=requires, active_backend=backend,
        note=_with_treg_reason(note, config),
    )
    if has_treg:
        _treg_out_of_balance(record, degrade=not has_deepline)
    return record


def _pinterest_record(config):
    return _sc_optin_record(config, "pinterest", "pinterest")


def _xiaohongshu_record(config):
    requires = (
        "logged-in Xiaohongshu browser-session service + "
        "INCLUDE_SOURCES=xiaohongshu (or --search xhs)"
    )
    entry = prescriptions.get("xiaohongshu", "service_unreachable")
    opted_in = "xiaohongshu" in env.include_sources(config)
    if config.get("XIAOHONGSHU_API_BASE"):
        if opted_in:
            return _record(
                status=health.OK, requires=requires,
                note=(
                    "XIAOHONGSHU_API_BASE configured; service reachability is not "
                    "probed (doctor makes no network calls)"
                ),
            )
        return _record(
            status="opt-in", requires=requires,
            fix="add xiaohongshu to INCLUDE_SOURCES (or request it via --search xhs)",
            note="XIAOHONGSHU_API_BASE configured; opt-in, runs only when opted in or requested",
        )
    return _record(
        status="opt-in",
        requires=requires,
        fix=_fix_text(entry),
        note=(
            "auto-probes http://localhost:18060 first, then "
            "http://host.docker.internal:18060"
        ),
    )


def _jobs_record(config):
    return _record(
        status="opt-in",
        requires="none; activates for company topics or --hiring-signals",
        note="on-demand source: no configuration needed",
    )


def _patents_record(config):
    """The patent digest. Like the share-price line it runs only for a topic
    that is a company, and a company may have published nothing, so a quiet
    run is the usual case; the note says so."""
    return _record(
        status="opt-in",
        requires="none (public USPTO search); activates for company topics",
        note=(
            "on-demand source: no configuration needed; no patents line is "
            "expected for topics that are not companies, for companies with "
            "no filings in the window, or if USPTO starts requiring sign-in"
        ),
    )


def _count_saved_briefs(memory_dir) -> int:
    """Cheap count of saved research briefs (directory listing, no file parse).

    Globs the ``*-raw*.md`` artifacts the engine writes, deliberately avoiding
    library.scan_library's read_text+parse of every file - a count does not
    need the parsed content, and the full scan adds real latency to every
    `doctor` run on a large library.
    """
    path = Path(memory_dir).expanduser()
    return sum(1 for _ in path.glob("*-raw*.md"))


def _library_record(config):
    """Local research library that feeds the report's 'From your library' block.

    This is not a network source - it reports how many saved briefs are indexed
    so the 'From your library' block's presence is explained on the health
    surface. Read-only and never fails the run: an empty store, a missing store,
    or a SQLite build without FTS5 all resolve to an informational OK line.
    """
    from . import library, library_index

    if not library_index.fts5_available():
        return _record(
            status=health.OK,
            requires="none (local SQLite)",
            note=(
                "search index unavailable (this SQLite build lacks FTS5); "
                "saved briefs still render, `library search` is disabled"
            ),
        )
    try:
        count = _count_saved_briefs(
            config.get("LAST30DAYS_MEMORY_DIR") or library.DEFAULT_MEMORY_DIR
        )
    except Exception:
        return _record(
            status=health.OK,
            requires="none (local SQLite)",
            note="local research library (powers the 'From your library' block)",
        )
    if count == 0:
        note = "no saved briefs yet - runs you save build this over time"
    else:
        plural = "brief" if count == 1 else "briefs"
        note = (
            f"{count} saved {plural}; powers the 'From your library' block "
            "(LAST30DAYS_LIBRARY_CONTEXT=off to hide)"
        )
    return _record(status=health.OK, requires="none (local SQLite)", note=note)


_SOURCE_BUILDERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "reddit": _reddit_record,
    "x": _x_record,
    "youtube": _youtube_record,
    "podcasts": _podcasts_record,
    "web": _web_record,
    "hackernews": _hackernews_record,
    "polymarket": _polymarket_record,
    "github": _github_record,
    "devto": _devto_record,
    "v2ex": _v2ex_record,
    "juejin": _juejin_record,
    "digg": _digg_record,
    "techmeme": _techmeme_record,
    "news_rss": _news_rss_record,
    "arxiv": _arxiv_record,
    "yahoo_finance": _yahoo_finance_record,
    "trustpilot": _trustpilot_record,
    "amazon": _amazon_record,
    "meta_ads": _meta_ads_record,
    "tiktok": _tiktok_record,
    "instagram": _instagram_record,
    "threads": _threads_record,
    "telegram": _telegram_record,
    "bluesky": _bluesky_record,
    "truthsocial": _truthsocial_record,
    "perplexity": _perplexity_record,
    "linkedin": _linkedin_record,
    "deepline": _deepline_record,
    "pinterest": _pinterest_record,
    "xiaohongshu": _xiaohongshu_record,
    "jobs": _jobs_record,
    "patents": _patents_record,
    "library": _library_record,
}


# ---------------------------------------------------------------------------
# Run-evidence overlay (U1): read the engine's last-report.json
#
# doctor predicts config health; a research run records what ACTUALLY happened
# per source in Report.source_status. Reading the last run lets doctor tell
# "configured" from "working" (the four-state audit) and powers --postmortem.
# This is a read-only reuse of the engine's existing report cache - no new
# writer. The schema stamp + filename mirror REPORT_CACHE_VERSION /
# _last_report_cache_path() in last30days.py (the same mirror pattern the
# doctor-cache block below already uses for its own schema stamp).
# ---------------------------------------------------------------------------

# Must equal last30days.REPORT_CACHE_VERSION: a stamp the engine no longer
# writes makes every run read as "No saved run found"
# (tests/test_doctor_postmortem_after_run.py holds the two together).
REPORT_CACHE_SCHEMA_VERSION = "last30days-report-cache/v2"
REPORT_CACHE_FILENAME = "last-report.json"
DEFAULT_REPORT_CACHE_TTL_SECONDS = 3600


def _last_report_path() -> Optional[Path]:
    """The engine's last-report.json, beside the doctor cache (None in clean mode)."""
    if env.CONFIG_DIR is None:
        return None
    return env.CONFIG_DIR / REPORT_CACHE_FILENAME


def load_run_evidence(
    config: Dict[str, Any], ttl_seconds: int = DEFAULT_REPORT_CACHE_TTL_SECONDS
) -> Dict[str, Any]:
    """Return the last research run's per-source outcomes, read-only.

    Shape: ``{"outcomes": {source: {state, items_returned, detail, fix_hint,
    at}}, "topic": str|None, "at": str|None, "fresh": bool, "present": bool}``.

    Any failure mode - absent file, unreadable, invalid JSON, schema mismatch,
    wrong shape - yields the empty, not-present result and never raises
    (doctor's exit-0 contract is absolute). ``fresh`` reflects the report TTL:
    ``--postmortem`` reads regardless of freshness (labeling the age), while the
    plain-``doctor`` overlay consumes only fresh evidence so a week-old run
    cannot mislabel a source as WORKING today.
    """
    empty = {"outcomes": {}, "topic": None, "at": None, "fresh": False, "present": False}
    path = _last_report_path()
    if path is None or not path.exists():
        return empty
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return empty
    if not isinstance(payload, dict):
        return empty
    if payload.get("schema") != REPORT_CACHE_SCHEMA_VERSION:
        return empty
    reports = payload.get("reports") or []
    if not reports or not isinstance(reports[0], dict):
        return empty
    report = reports[0].get("report")
    if not isinstance(report, dict):
        return empty
    raw_status = report.get("source_status") or {}
    outcomes: Dict[str, Any] = {}
    if isinstance(raw_status, dict):
        for source, outcome in raw_status.items():
            if not isinstance(outcome, dict):
                continue
            state = outcome.get("state")
            if not isinstance(state, str):
                continue
            outcomes[source] = {
                "state": state,
                "items_returned": int(outcome.get("items_returned") or 0),
                "detail": outcome.get("detail"),
                "fix_hint": outcome.get("fix_hint"),
                "at": outcome.get("at"),
            }
    timestamp = payload.get("timestamp")
    return {
        "outcomes": outcomes,
        "topic": payload.get("topic"),
        "at": timestamp or report.get("generated_at"),
        "fresh": bool(env.is_timestamp_fresh(timestamp, ttl_seconds)),
        "present": True,
    }


# ---------------------------------------------------------------------------
# Backup + comment sub-lanes (U7 / R8, R9)
#
# Backups (Reddit's SC backfill, YouTube's SC transcript/search backstop, X's
# cookie-vs-key dual path) and comment lanes (youtube/tiktok/instagram) are not
# independent sources - they are capabilities of their parent. doctor surfaces
# them as indented sub-lines so "is a backup armed when yt-dlp is rate-limited?"
# is answerable at a glance without inventing fake sources.
# ---------------------------------------------------------------------------

def _x_auth_path(config: Dict[str, Any]) -> Dict[str, Any]:
    """The "X auth path" sub-lane, routed through the X policy.

    Off an official-only host the wording is unchanged (key-backed, cookie
    path, or nothing armed). On one it names only the official path: the
    connector lane when declared, else the bearer (with the about-a-week
    caveat), the xAI key, or xurl; a pinned non-official backend is named
    once, on the will-use line, never here.
    """
    policy = env.x_policy(config)
    if not policy.official_only:
        has_key = bool(config.get("XAI_API_KEY") or config.get("XQUIK_API_KEY"))
        cookie = bool(
            env.x_pending_browser_auth(config, local_only=True)
            and health.probe_dependency("node").status == health.OK
        )
        if has_key and proxy.is_sentinel(config.get("XAI_API_KEY")) and not config.get("XQUIK_API_KEY"):
            note = "xAI via API key (verified, cookie-free; paid per call)"
        elif has_key:
            note = "XAI_API_KEY key-backed path (verified, cookie-free)"
        elif cookie:
            note = (
                "browser-cookie path primary; add XAI_API_KEY for a verified "
                "cookie-free backup"
            )
        else:
            note = "no auth path armed"
        return {"name": "X auth path", "armed": has_key or cookie, "note": note}
    if env.x_host_lane_declared(config):
        return {"name": "X auth path", "armed": True, "note": X_CONNECTOR_ARMED}
    source = env.get_x_source(config, local_only=True)
    if source == "xapi":
        note = f"X_BEARER_TOKEN path ({X_BEARER_CAVEAT})"
    elif source == "xai" and proxy.is_sentinel(config.get("XAI_API_KEY")):
        note = "xAI licensed path via API key"
    elif source == "xai":
        note = "XAI_API_KEY licensed path (console.x.ai)"
    elif source == "xurl":
        note = "X API through the xurl CLI (stored app-only bearer)"
    elif source:
        note = "explicit backend pin"
    else:
        note = (
            "no official X path armed (use Grok Bot's built-in X tools or add the X for Grok Bot plugin, or set "
            "X_BEARER_TOKEN or XAI_API_KEY)"
        )
    return {"name": "X auth path", "armed": bool(source), "note": note}


# One row per keyless Reddit path (site search, each keyless web rung, the
# Arctic Shift archive), with the last run's outcome read back from
# last-report.json, any persisted skip, and what to do about it.
_REDDIT_PATH_LABELS = (
    ("search", "Reddit site search"),
    ("brave", "Brave web search"),
    ("ddg", "DuckDuckGo web search"),
    ("startpage", "Startpage web search"),
    ("arctic", "Arctic Shift archive"),
)


def _reddit_last_run(path: str, outcomes: Dict[str, str]) -> Optional[str]:
    """This path's outcome in the saved run: a failure token, ``served``, or None."""
    if path in outcomes:
        return outcomes[path]
    if path in reddit_health.WEB_RUNGS and outcomes.get("web") == "served":
        return "served"
    return None


def _reddit_path_action(path: str, last_run: Optional[str], until: Optional[str]) -> str:
    if until:
        return "none needed while another path serves; the skip lifts at the time shown"
    if last_run == reddit_health.BLOCKED:
        if path == "search":
            return "none: Reddit refuses its site search on this network, so the web floor serves instead"
        return "none needed while another path serves; a refused path is skipped for 6 h"
    if last_run == reddit_health.THROTTLED:
        return "none: a rate limit skips this path for one run only"
    if last_run == reddit_health.DOWN:
        if path == "arctic":
            return "wait for Arctic Shift to recover; threads keep their search-result data meanwhile"
        return "none: the next run asks it again"
    if last_run == reddit_health.SKIPPED_CACHED:
        return "none: a recent refusal was still in force; the skip expires after 6 h"
    return "none"


def _reddit_session_row(config: Dict[str, Any], outcomes: Dict[str, str]) -> Dict[str, Any]:
    """The logged-in session's row: its consent state, the browser setup
    recorded, whether this run would use it, and its last outcome. Reads the
    config and the health cache only, never a cookie (the gate is pure)."""
    from datetime import datetime, timedelta, timezone

    consent = env.reddit_consent_state(config)
    browser = str(config.get(env.REDDIT_FROM_BROWSER_VAR) or "")
    probe = dict(config)
    probe["_BROWSER_COOKIE_MODE"] = "read"  # doctor itself is plan-only
    allowed, why = env.reddit_session_gate(probe)
    entry = reddit_health.entries().get("session") or {}
    until = None
    if entry.get("state") == reddit_health.BLOCKED:
        try:
            at = datetime.fromisoformat(str(entry.get("at")))
            at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
            lift = at + timedelta(seconds=reddit_health.SKIP_TTL_SECONDS)
            if lift > datetime.now(timezone.utc):
                until = lift.strftime("%Y-%m-%d %H:%M UTC")
        except (TypeError, ValueError):
            pass
    last_run = outcomes.get("session")
    if consent != "granted":
        action = (
            "off: you declined it" if consent == "refused"
            else "off: opt in with setup --reddit-session (reads your reddit.com login)"
        )
    elif not allowed:
        action = f"off this run: {why}"
    elif last_run == reddit_health.SESSION_EXPIRED or str(entry.get("reason") or "").startswith("session-expired"):
        action = f"log in to reddit.com in {browser or 'your browser'}; a new login clears the skip"
    else:
        action = "none"
    return {
        "path": "session",
        "name": "Logged-in Reddit session",
        "consent": consent,
        "browser": browser or None,
        "would_run": allowed,
        "last_run": last_run,
        "skip_until": until,
        "action": action,
    }


def _reddit_path_rows(
    outcome: Optional[Dict[str, Any]], config: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Doctor rows for the Reddit paths. Reads the health cache and the saved
    run only: no request, no cookie."""
    outcomes = reddit_health.parse_detail((outcome or {}).get("detail"))
    rows: List[Dict[str, Any]] = [_reddit_session_row(config or {}, outcomes)]
    for path, label in _REDDIT_PATH_LABELS:
        until_dt = reddit_health.skip_until(path)
        until = until_dt.strftime("%Y-%m-%d %H:%M UTC") if until_dt else None
        last_run = _reddit_last_run(path, outcomes)
        rows.append({
            "path": path,
            "name": label,
            "last_run": last_run,
            "skip_until": until,
            "action": _reddit_path_action(path, last_run, until),
        })
    return rows


def _mark_reddit_skips_cleared(report: Dict[str, Any], cleared: List[str]) -> None:
    """Note on each Reddit row whose skip this doctor run cleared."""
    record = (report.get("sources") or {}).get("reddit") or {}
    for row in record.get("paths") or []:
        if row.get("path") in cleared:
            row["skip_cleared"] = True
            row["action"] = "doctor cleared this skip; the next run asks this path again"


def _reddit_sc_last_run(outcome: Optional[Dict[str, Any]]) -> str:
    detail = str((outcome or {}).get("detail") or "")
    if not detail:
        return ""
    if "ScrapeCreators backfill failed" in detail:
        return "; last run: backfill failed"
    if reddit_health.parse_detail(detail).get("sc") == "served":
        return "; last run: backfill served"
    if "ScrapeCreators backfill ran" in detail:
        return "; last run: backfill ran, added nothing"
    return "; last run: not needed"


def _sub_lanes_for(source: str, config: Dict[str, Any]):
    """Return (backups, comments) metadata for a source, or ([], None)."""
    backups: List[Dict[str, Any]] = []
    comments: Optional[Dict[str, Any]] = None
    has_sc = bool(config.get("SCRAPECREATORS_API_KEY"))
    if source == "reddit":
        floor = env.reddit_sc_min_items(config)
        if floor > 0:
            note = f"fills in when results fall below the {floor}-item floor"
        else:
            note = "fills in when the free public path returns nothing"
        backups.append({"name": "ScrapeCreators backfill", "armed": has_sc, "note": note})
    elif source == "youtube":
        backups.append({
            "name": "ScrapeCreators transcript/search backstop",
            "armed": env.is_youtube_sc_available(config),
            "note": "used when yt-dlp is rate-limited or bot-gated",
        })
        comments = {"enabled": bool(env.is_youtube_comments_available(config))}
    elif source == "x":
        backups.append(_x_auth_path(config))
    elif source == "tiktok":
        comments = {"enabled": bool(env.is_tiktok_comments_available(config))}
        backups.append({
            "name": "yt-dlp + web discovery",
            "armed": env.is_shortform_oss_available(config, "tiktok"),
            "note": (
                "used when ScrapeCreators is missing or 402s; via "
                + ", ".join(env.shortform_discovery_sources(config, "tiktok"))
            ),
        })
    elif source == "instagram":
        comments = {"enabled": bool(env.is_instagram_comments_available(config))}
        backups.append({
            "name": "yt-dlp + web discovery",
            "armed": env.is_shortform_oss_available(config, "instagram"),
            "note": (
                "used when ScrapeCreators is missing or 402s; best effort, low recall; via "
                + ", ".join(env.shortform_discovery_sources(config, "instagram"))
            ),
        })
    return backups, comments


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def _engine_version() -> str:
    try:
        from . import render

        version = render._skill_version()
    except Exception:
        version = None
    # render's parent-walking helper falls back to "?"; doctor says "unknown".
    if not version or version == "?":
        return "unknown"
    return version


def _setup_block(config: Dict[str, Any]) -> Dict[str, Any]:
    # A lane served by the API-key proxy is not a key the user holds.
    keys_present = {
        var: bool(config.get(var)) and not proxy.is_sentinel(config.get(var))
        for var in KEY_PRESENCE_VARS
    }
    keys_present["x_browser_cookies"] = bool(
        config.get("AUTH_TOKEN") and config.get("CT0")
    )
    keys_present["bluesky_app_password"] = bool(
        config.get("BSKY_HANDLE") and config.get("BSKY_APP_PASSWORD")
    )
    return {
        "setup_complete": env.is_setup_complete(config),
        "keys_present": keys_present,
        # Paid lanes served through LAST30DAYS_API_MODE=proxy (names only).
        "via_api_key": proxy.via_api_key(config),
        # get_config() rejected these before any presence check ran, so
        # keys_present already reads them as absent. Carrying the names here is
        # what lets the text renderer say *why* they are absent instead of
        # leaving the user to read "credentials present: none". Only keys left
        # unset are listed: one whose placeholder fell through to a real
        # lower-priority credential is configured and does not appear.
        "unsubstituted_templates": env.templated_config_keys(config),
    }


def _brief_capture_hooks_block(config: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only summary of installed brief-capture hooks and archived finished briefs."""
    from . import brief_capture, hook_installer, library

    memory_dir = Path(
        config.get("LAST30DAYS_MEMORY_DIR") or library.DEFAULT_MEMORY_DIR
    ).expanduser()
    finished_dir = memory_dir / brief_capture.FINISHED_SUBDIR
    finished_count = (
        sum(1 for _ in finished_dir.glob("*.md")) if finished_dir.is_dir() else 0
    )
    return {
        "harnesses": hook_installer.hook_status(),
        "finished_briefs": finished_count,
        "finished_dir": str(finished_dir),
    }


def _permissions_block(config: Dict[str, Any]) -> Dict[str, Any]:
    """Secret-free permission summary via the existing preflight provider."""
    from . import pipeline

    diag = pipeline.diagnose(config, None, safe=True)
    return diag["permission_preflight"]


def _is_excluded(source: str, excluded: set[str]) -> bool:
    return source in excluded or (source == "podcasts" and "youtube" in excluded)


def _excluded_record(source: str, config: Dict[str, Any]) -> Dict[str, Any]:
    raw_excluded = env.exclude_sources(config)
    inherited_youtube = (
        source == "podcasts"
        and "podcasts" not in raw_excluded
        and "youtube" in raw_excluded
    )
    if inherited_youtube:
        tokens = env.excluded_source_tokens("youtube", config) or ["youtube"]
    else:
        tokens = env.excluded_source_tokens(source, config) or [source]
    token_list = ", ".join(tokens)
    if len(tokens) == 1:
        fix_tokens = tokens[0]
    elif len(tokens) == 2:
        fix_tokens = f"{tokens[0]} and {tokens[1]}"
    else:
        fix_tokens = f"{', '.join(tokens[:-1])}, and {tokens[-1]}"
    descriptor = backends.DESCRIPTORS.get(source)
    extra: Dict[str, Any] = {}
    if descriptor is not None:
        extra.update(
            mode=descriptor.mode,
            backends_list=[],
            active_backend=None,
            pin_var=descriptor.pin_var,
            pin_flag=descriptor.pin_flag,
            pinned=False,
        )
    note = (
        f"excluded via EXCLUDE_SOURCES ({token_list}); pass --search podcasts to override"
        if inherited_youtube
        else f"excluded via EXCLUDE_SOURCES ({token_list})"
    )
    return _record(
        status="excluded",
        note=note,
        fix=f"remove {fix_tokens} from EXCLUDE_SOURCES to re-enable",
        **extra,
    )


def build_report(config: Dict[str, Any]) -> Dict[str, Any]:
    """Aggregate every health provider into one report dict.

    Per-source exceptions are isolated: a failing builder yields an
    ``error`` record for that source and the rest of the report survives.
    """
    excluded = env.exclude_sources(config)

    def _build_one(name: str) -> Dict[str, Any]:
        if _is_excluded(name, excluded):
            return _excluded_record(name, config)
        try:
            return _SOURCE_BUILDERS[name](config)
        except Exception as exc:  # one bad probe must not blank the report
            return _record(
                status=health.ERROR,
                detail=f"probe failed: {type(exc).__name__}: {exc}",
                fix=_fix_text(prescriptions.get(name, "probe_error")),
            )

    # Builders are independent probes (subprocess/filesystem bound), so run
    # them concurrently. ``pool.map`` preserves SOURCE_ORDER, keeping the
    # sources dict insertion order — and render grouping — deterministic.
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(8, len(SOURCE_ORDER))
    ) as pool:
        sources: Dict[str, Dict[str, Any]] = dict(
            zip(SOURCE_ORDER, pool.map(_build_one, SOURCE_ORDER))
        )

    # U1: overlay the last research run's per-source outcome onto each record
    # so the audit layer can tell "configured" from "actually working".
    # U2: derive each record's four-state audit bucket (probe evidence, when a
    # live probe runs, is layered on in run() before render).
    evidence = load_run_evidence(config)
    for source, record in sources.items():
        if _is_excluded(source, excluded):
            record["run_outcome"] = None
            record["audit_state"] = audit_state(source, record, None)
            continue
        record["run_outcome"] = evidence["outcomes"].get(source) if evidence["fresh"] else None
        record["audit_state"] = audit_state(source, record, record["run_outcome"])

    # U3: annotate each CLI-dependent source with its binary's health so the
    # per-source marker and the dedicated CLI-health block can render (R2).
    # Cache per binary name so sources sharing one CLI (e.g. youtube + podcasts
    # sharing yt-dlp) do not spawn duplicate probes.
    cli_probes: Dict[str, Any] = {}
    for source, cli_name in CLI_DEPENDENCIES.items():
        if _is_excluded(source, excluded) or _cli_not_needed(source, config):
            continue
        record = sources.get(source)
        if record is None:
            continue
        if cli_name not in cli_probes:
            try:
                cli_probes[cli_name] = health.probe_dependency(cli_name)
            except Exception:
                cli_probes[cli_name] = None
        probe = cli_probes[cli_name]
        if probe is None:
            continue
        record["cli"] = {
            "name": cli_name,
            "status": probe.status,
            "off_path": bool(getattr(probe, "off_path", False)),
            "detail": probe.detail,
            "optional": source in _OPTIONAL_CLI_SOURCES,
        }

    # U7: attach backup + comment sub-lanes to their parent source.
    for source, record in sources.items():
        if _is_excluded(source, excluded):
            continue
        backups, comments = _sub_lanes_for(source, config)
        if backups:
            record["backups"] = backups
        if comments is not None:
            record["comments"] = comments

    # Reddit: one row per path, from the health cache and the saved run (any
    # age: the row says what the last run saw, the skip says what is in force).
    reddit_record = sources.get("reddit")
    if reddit_record is not None and not _is_excluded("reddit", excluded):
        reddit_outcome = evidence["outcomes"].get("reddit")
        try:
            reddit_record["paths"] = _reddit_path_rows(reddit_outcome, config)
        except Exception:
            pass
        for backup in reddit_record.get("backups") or []:
            if backup.get("name") == "ScrapeCreators backfill":
                backup["note"] = f"{backup.get('note') or ''}{_reddit_sc_last_run(reddit_outcome)}"

    # Sequential on purpose: the permission preflight composes pipeline
    # diagnostics and must not race the source builders.
    try:
        permissions = _permissions_block(config)
    except Exception as exc:
        permissions = {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}

    try:
        brief_hooks = _brief_capture_hooks_block(config)
    except Exception as exc:
        brief_hooks = {"error": f"{type(exc).__name__}: {exc}", "harnesses": {}, "finished_briefs": 0}

    return {
        "engine_version": _engine_version(),
        "config": {
            "global_env": str(env.CONFIG_FILE) if env.CONFIG_FILE else None,
            "config_source": config.get("_CONFIG_SOURCE"),
            # The resolved host value, so a missing export is visible.
            "host": env.x_policy(config).host or None,
            # A .env line cannot declare the X connector lane.
            "host_lane_file_ignored": bool(config.get("_X_HOST_LANE_FILE_IGNORED")),
        },
        "setup": _setup_block(config),
        "rust_core": rust_accel.status(),
        "brief_capture_hooks": brief_hooks,
        "permissions": permissions,
        "sources": sources,
        "mode": "config",
        "run_evidence": {
            "present": evidence["present"],
            "fresh": evidence["fresh"],
            "topic": evidence["topic"],
            "at": evidence["at"],
        },
    }


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------

def render_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True)


def _cli_marker(record: Dict[str, Any]) -> str:
    """Inline `[CLI: name ✓]` / `[keyless]` marker (populated by U3)."""
    cli = record.get("cli")
    if not cli:
        return ""
    name = cli.get("name")
    if cli.get("status") == health.OK:
        return f" [CLI: {name} ✓]"
    if cli.get("off_path"):
        return f" [CLI: {name} ✗ off-PATH]"
    return f" [CLI: {name} ✗ {cli.get('status')}]"


def _run_evidence_suffix(record: Dict[str, Any], state: str) -> str:
    """Last-run outcome tail for a source line (R4)."""
    ro = record.get("run_outcome")
    if not ro:
        if state == AUDIT_UNVERIFIED:
            return "  [no recent run]"
        return ""
    st = ro.get("state")
    count = ro.get("items_returned") or 0
    detail = ro.get("detail")
    if st in _RUN_WORKING_STATES:
        if count:
            return f"  [✓ {count} items last run]"
        return "  [✓ ran clean, 0 matches last run]"
    if st == health.PARTIAL:
        tail = f" ({detail})" if detail else ""
        return f"  [⚠ partial last run{tail}]"
    tail = detail or st
    return f"  [✕ {tail} last run]"


def _audit_source_line(name: str, record: Dict[str, Any], state: str) -> str:
    glyph = AUDIT_GLYPHS.get(state, "?")
    parts = [f"  {glyph} {name}{_cli_marker(record)}"]
    descriptors: List[str] = []
    if record.get("status") not in (health.OK,):
        descriptors.append(record["status"])
    if record.get("note"):
        descriptors.append(record["note"])
    elif record.get("detail") and record.get("tier") != TIER_OK:
        descriptors.append(record["detail"])
    if descriptors:
        parts.append(" — " + "; ".join(descriptors))
    if (record.get("probe") or {}).get("partial"):
        parts.append("; " + str(record["probe"].get("detail") or "partial probe"))
    evidence = _run_evidence_suffix(record, state)
    if evidence:
        parts.append(evidence)
    # fix is only ever populated when there is something actionable, so
    # render it whenever present — an ok-tier record can carry one (the
    # youtube transcription-key note) and must not lose it in text mode.
    if record.get("fix"):
        parts.append(f"; fix: {record['fix']}")
    # Backup / comment sub-lanes render on their own indented lines (U7),
    # after the primary line (with its fix) is complete.
    for sub in _sub_lane_lines(record):
        parts.append("\n" + sub)
    return "".join(parts)


def _sub_lane_lines(record: Dict[str, Any]) -> List[str]:
    """Indented backup/comment sub-lane lines under a source (R8, R9)."""
    lines: List[str] = []
    for row in record.get("paths") or []:
        seen = row.get("last_run") or "no saved run"
        parts = [f"last run {seen}" if row.get("last_run") else seen]
        if row.get("consent"):
            browser = f" ({row['browser']})" if row.get("browser") else ""
            parts.insert(0, f"consent {row['consent']}{browser}")
        if row.get("skip_until"):
            parts.append(f"skipped until {row['skip_until']}")
        lines.append(
            f"      path: {row['name']} - {'; '.join(parts)} - action: {row.get('action') or 'none'}"
        )
    for backup in record.get("backups") or []:
        state = "armed" if backup.get("armed") else "off"
        note = f" - {backup['note']}" if backup.get("note") else ""
        lines.append(f"      backup: {backup['name']} — {state}{note}")
    comments = record.get("comments")
    if comments is not None:
        state = "on" if comments.get("enabled") else "off"
        lines.append(f"      comments: {state}")
    return lines


def _cli_health_lines(report: Dict[str, Any]) -> List[str]:
    """Dedicated CLI-health block (R2): one row per unique CLI binary,
    grouping sources that share a binary, plus a note naming keyless sources.
    """
    sources = report.get("sources") or {}
    grouped: Dict[str, Dict[str, Any]] = {}
    for source in SOURCE_ORDER:
        cli = (sources.get(source) or {}).get("cli")
        if not cli:
            continue
        name = cli["name"]
        if name not in grouped:
            grouped[name] = {"cli": cli, "sources": [source]}
        else:
            grouped[name]["sources"].append(source)
    rows: List[str] = []
    for name, entry in grouped.items():
        cli = entry["cli"]
        source_list = ", ".join(entry["sources"])
        ok = cli.get("status") == health.OK
        glyph = "✓" if ok else "✗"
        detail = cli.get("detail") or cli.get("status")
        tail = ""
        if not ok:
            if cli.get("off_path"):
                tail = " (installed off-PATH)"
            elif cli.get("optional"):
                tail = " (optional)"
        rows.append(f"  {glyph} {name} — {source_list}{tail}: {detail}")
    if not rows:
        return []
    return (
        ["CLI health (downloaded binaries):"]
        + rows
        + ["  · Reddit, Hacker News, Polymarket need no CLI (keyless)"]
    )


def render_text(report: Dict[str, Any]) -> str:
    lines: List[str] = [f"last30days doctor — engine v{report['engine_version']}"]
    config_block = report.get("config") or {}
    if config_block.get("global_env"):
        line = f"config: {config_block['global_env']}"
        if config_block.get("config_source"):
            line += f" (source: {config_block['config_source']})"
        lines.append(line)
    host = config_block.get("host")
    if host:
        lines.append(f"host: {host} ({env.X_HOST_VAR})")
    else:
        lines.append(f"host: not set ({env.X_HOST_VAR} unset; default X policy)")
    if config_block.get("host_lane_file_ignored"):
        lines.append(
            f"note: a {env.X_HOST_LANE_VAR} line in .env cannot declare the X "
            "connector lane (ignored); export it in the process environment "
            "for the session instead"
        )

    setup = report.get("setup") or {}
    present = sorted(
        name for name, is_set in (setup.get("keys_present") or {}).items() if is_set
    )
    setup_state = "complete" if setup.get("setup_complete") else "not recorded"
    lines.append(
        f"setup: {setup_state}; credentials present: "
        + (", ".join(present) if present else "none")
        + " (values never shown)"
    )
    via_key = setup.get("via_api_key") or []
    if via_key:
        lines.append(
            "paid lanes via API key (LAST30DAYS_API_MODE=proxy): " + ", ".join(via_key)
        )
    templated = setup.get("unsubstituted_templates") or []
    if templated:
        lines.append(
            "note: unsubstituted config template(s), counted as unset: "
            + ", ".join(templated)
            + " (set a real value or remove each)"
        )

    permissions = report.get("permissions") or {}
    if permissions.get("status"):
        browser = ((permissions.get("local_reads") or {}).get("browser_cookies") or {})
        lines.append(
            f"permissions: {permissions['status']}"
            + (f"; browser cookies: {browser.get('status')}" if browser else "")
        )

    rc = report.get("rust_core") or {}
    if rc:
        if rc.get("active"):
            ver = f" v{rc['installed_version']}" if rc.get("installed_version") else ""
            lines.append(f"compute core: rust (last30days-core{ver}, {rc.get('binary_path')})")
        elif rc.get("mode") == "python":
            lines.append("compute core: python (LAST30DAYS_ENGINE=python)")
        elif rc.get("state") == "disabled_after_error":
            detail = rc.get("detail") or "worker error"
            lines.append(
                f"compute core: python fallback (last30days-core disabled after runtime error: {detail})"
            )
        elif rc.get("binary_path"):
            lines.append(
                f"compute core: rust binary discovered at {rc.get('binary_path')} "
                "(protocol not yet verified)"
            )
        else:
            lines.append(
                "compute core: python fallback (last30days-core binary not installed; "
                "run `last30days.py setup` to install)"
            )

    run_ev = report.get("run_evidence") or {}
    if run_ev.get("present") and run_ev.get("fresh"):
        topic = run_ev.get("topic") or "last run"
        lines.append(
            f"last run: {topic} - overlaying actual source outcomes below"
        )
    elif run_ev.get("present"):
        lines.append(
            "last run: found but stale - run `doctor --postmortem` to inspect it"
        )

    grouped: Dict[str, List[str]] = {state: [] for state, _ in AUDIT_GROUPS}
    for name, record in (report.get("sources") or {}).items():
        state = record.get("audit_state") or audit_state(
            name, record, record.get("run_outcome")
        )
        grouped.setdefault(state, []).append(_audit_source_line(name, record, state))

    for state, header in AUDIT_GROUPS:
        entries = grouped.get(state) or []
        lines.append("")
        lines.append(f"{AUDIT_GLYPHS.get(state, '')} {header}:")
        if entries:
            lines.extend(entries)
        else:
            lines.append("  (none)")

    cli_block = _cli_health_lines(report)
    if cli_block:
        lines.append("")
        lines.extend(cli_block)

    hooks_info = report.get("brief_capture_hooks") or {}
    harnesses = hooks_info.get("harnesses") or {}
    if harnesses:
        active = [
            f"{name} ({entry['status']})"
            for name, entry in harnesses.items()
            if entry.get("status") in {"installed", "plugin-active"}
        ]
        finished_count = hooks_info.get("finished_briefs", 0)
        if active:
            active_label = ", ".join(active)
        else:
            bundled_note = (
                " (Claude plugin hook available when installed as a plugin)"
                if (harnesses.get("claude") or {}).get("plugin_bundled_available")
                else ""
            )
            active_label = (
                f"none active{bundled_note} — run `last30days.py setup --install-hooks`"
            )
        lines.append("")
        lines.append(f"brief capture hooks: {active_label}; finished briefs: {finished_count}")

    lines.append("")
    lines.append(
        "doctor reports problems without failing; run the printed fixes, "
        "then re-run doctor"
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Post-mortem (U4 / R5): what actually happened on the last run
#
# Unlike plain doctor (config prediction), --postmortem reads the last run's
# per-source SourceOutcome and reports what broke, at any age (labeled). It is
# a reader of the same last-report.json the overlay uses - no new persistence.
# ---------------------------------------------------------------------------

def _age_label(iso: Any) -> str:
    if not iso:
        return ""
    try:
        ts = datetime.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    secs = int(
        (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    )
    if secs < 0:
        return ""
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def build_postmortem(config: Dict[str, Any]) -> Dict[str, Any]:
    """Assemble the last run's per-source outcomes (any age) for --postmortem."""
    evidence = load_run_evidence(config)
    return {
        "engine_version": _engine_version(),
        "mode": "postmortem",
        "present": evidence["present"],
        "topic": evidence["topic"],
        "at": evidence["at"],
        "outcomes": evidence["outcomes"],
    }


def _postmortem_state_label(source: str, outcome: Dict[str, Any]) -> str:
    """State label for a failed post-mortem line.

    ``payment-required`` reads as "credits exhausted" ("X API credits
    exhausted" for X) so the fix is obvious at a glance: top up, not re-login.
    Every other state prints as its raw name.
    """
    state = str(outcome.get("state") or "")
    if state == health.PAYMENT_REQUIRED:
        return health.credits_exhausted_label(source)
    return state


def render_postmortem_text(pm: Dict[str, Any]) -> str:
    lines = [f"last30days post-mortem — engine v{pm['engine_version']}"]
    if not pm.get("present"):
        lines.append("")
        lines.append(
            "No saved run found - run `/last30days <topic>` first, or "
            "`doctor --probe` for a live check."
        )
        return "\n".join(lines) + "\n"
    topic = pm.get("topic") or "last run"
    age = _age_label(pm.get("at"))
    lines.append(f"last run: {topic}" + (f" ({age})" if age else ""))

    failed, partial, succeeded, skipped = [], [], [], []
    for source, outcome in (pm.get("outcomes") or {}).items():
        state = outcome.get("state")
        if state in _RUN_WORKING_STATES:
            succeeded.append((source, outcome))
        elif state == health.PARTIAL:
            partial.append((source, outcome))
        elif state == health.SKIPPED_UNCONFIGURED:
            skipped.append((source, outcome))
        else:
            failed.append((source, outcome))

    if failed:
        lines.append("")
        lines.append("Failed:")
        for source, outcome in failed:
            detail = outcome.get("detail") or outcome.get("state")
            lines.append(f"  ✕ {source} — {_postmortem_state_label(source, outcome)}: {detail}")
            if outcome.get("fix_hint"):
                lines.append(f"    fix: {outcome['fix_hint']}")
    if partial:
        lines.append("")
        lines.append("Partial:")
        for source, outcome in partial:
            count = outcome.get("items_returned") or 0
            detail = outcome.get("detail")
            tail = f" — {detail}" if detail else ""
            lines.append(f"  ⚠ {source} ({count} items){tail}")
            if outcome.get("fix_hint"):
                lines.append(f"    fix: {outcome['fix_hint']}")
    if succeeded:
        lines.append("")
        def _succeeded_label(source: str, outcome: Dict[str, Any]) -> str:
            count = outcome.get("items_returned") or 0
            detail = outcome.get("detail")
            if detail:
                noun = "item" if count == 1 else "items"
                return f"{source} ({count} {noun}; {detail})"
            return f"{source} ({count})"

        names = ", ".join(_succeeded_label(s, o) for s, o in succeeded)
        lines.append(f"Succeeded: {names}")
    if skipped:
        lines.append("")
        lines.append(
            "Skipped (not configured): " + ", ".join(s for s, _ in skipped)
        )
    if not failed and not partial:
        lines.append("")
        lines.append("No failures on the last run.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Cross-invocation cache (U5 / R5, KTD 8)
#
# Doctor writes its JSON result beside the existing ``last-run.json``
# convention (env.CONFIG_DIR) so the SKILL.md standing rule's pre-research
# check costs one file read on the healthy path instead of a dozen probe
# subprocesses. ``--cached`` serves the stored report within the TTL and
# falls through to a live run (rewriting the cache) when the file is stale,
# absent, or corrupt — corruption is treated as absence, never a crash.
# An explicit ``doctor`` (no ``--cached``) always runs live and refreshes.
#
# The payload carries a schema stamp (mirrors REPORT_CACHE_VERSION in
# last30days.py) and a config fingerprint — a sha256 over the same
# non-secret signals doctor already reports (key-presence booleans, backend
# pin values, INCLUDE_SOURCES). A schema or fingerprint mismatch is treated
# as stale, so a credential or pin change can never serve yesterday's
# conclusions. Served reports carry ``from_cache`` + ``generated_at`` so
# consumers can see staleness instead of inferring it.
# ---------------------------------------------------------------------------

CACHE_FILENAME = "doctor-cache.json"

# Bump when the cached payload/report shape changes incompatibly; a
# mismatched (or absent) stamp is treated as an absent cache.
DOCTOR_CACHE_SCHEMA_VERSION = "last30days-doctor-cache/v1"

# TTL in SECONDS (env-tunable via LAST30DAYS_DOCTOR_TTL; registered in
# lib/env.py's get_config key list so a .env-set value is not swallowed).
DEFAULT_CACHE_TTL_SECONDS = 900

# Config vars whose values must never land in the cache file. Doctor output
# carries no secrets by design (key presence is booleans only); this belt-and-
# suspenders check refuses to persist the cache if a seeded value ever leaks.
_SECRET_CONFIG_VARS = KEY_PRESENCE_VARS + (
    "AUTH_TOKEN",
    "CT0",
    "APIFY_API_TOKEN",
    "LAST30DAYS_PUBLISH_PASSWORD",
    "LAST30DAYS_API_KEY",
    env.REDDIT_SESSION_COOKIE_VAR,
)

# Backend pin vars folded into the config fingerprint. Pin values are
# backend names (e.g. "bird"), never secrets. The host key and the X
# connector lane signal join them: both are non-secret switches that
# change every X conclusion, so a cached report must not outlive them.
_FINGERPRINT_PIN_VARS = (
    env.WEB_BACKEND_PIN_VAR,
    env.X_BACKEND_PIN_VAR,
    env.REDDIT_BACKEND_PIN_VAR,
    env.YOUTUBE_BACKEND_PIN_VAR,
    env.X_HOST_VAR,
    env.X_HOST_LANE_VAR,
    # The Reddit session's consent and browser change the session row.
    env.REDDIT_CONSENT_VAR,
    env.REDDIT_FROM_BROWSER_VAR,
    # The treg disclosure answer turns LinkedIn, Amazon and the person lane
    # on or off.
    treg.DISCLOSURE_VAR,
)

# Top-level report keys the renderers read unguarded; a cached report
# missing any of them is treated as corrupt (absent), never rendered.
_REQUIRED_REPORT_KEYS = ("engine_version", "config", "setup", "permissions", "sources")


def cache_path() -> Optional[Path]:
    """The doctor cache file, beside last-run.json (None in clean mode)."""
    if env.CONFIG_DIR is None:
        return None
    return env.CONFIG_DIR / CACHE_FILENAME


def cache_ttl_seconds(config: Dict[str, Any]) -> int:
    """LAST30DAYS_DOCTOR_TTL in seconds; process env > config; default 900."""
    raw: Any = os.environ.get("LAST30DAYS_DOCTOR_TTL")
    if raw is None:
        raw = (config or {}).get("LAST30DAYS_DOCTOR_TTL")
    if raw is None or raw == "":
        return DEFAULT_CACHE_TTL_SECONDS
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_CACHE_TTL_SECONDS


def _is_fresh(timestamp: Any, ttl_seconds: int) -> bool:
    return env.is_timestamp_fresh(timestamp, ttl_seconds)


def _config_fingerprint(config: Dict[str, Any]) -> str:
    """sha256 over the non-secret config signals doctor already reports.

    Inputs are key-presence BOOLEANS (never credential values — the same
    ``keys_present`` set the setup block renders), backend pin values
    (backend names, not secrets), and non-secret switches affecting doctor's
    conclusions. Adding or removing a credential, changing a pin, or toggling
    any tracked source/host/storage knob yields a new fingerprint, so
    ``read_cached_report`` treats the old cache as stale.
    """
    config = config or {}

    def _cfg_or_env(key: str) -> str:
        raw = config.get(key)
        if raw is None:
            raw = os.environ.get(key)
        return str(raw or "")

    from . import permission_preflight

    raw_hosted_key = config.get("LAST30DAYS_API_KEY")
    if raw_hosted_key is None:
        raw_hosted_key = env.read_secret_env("LAST30DAYS_API_KEY")
    hosted_key_present = (
        bool(str(raw_hosted_key or "").strip()) and not proxy.is_sentinel(raw_hosted_key)
    )
    hosted_api_base = _cfg_or_env("LAST30DAYS_API_BASE").strip()
    if not hosted_api_base:
        hosted_endpoint_state = "unset"
    elif permission_preflight._valid_hosted_api_base(hosted_api_base):
        hosted_endpoint_state = "valid"
    else:
        hosted_endpoint_state = "invalid"

    signals = {
        "keys_present": _setup_block(config)["keys_present"],
        "via_api_key": proxy.via_api_key(config),
        "hosted_key_present": hosted_key_present,
        "hosted_api_mode": _cfg_or_env("LAST30DAYS_API_MODE").strip().lower(),
        "hosted_endpoint_state": hosted_endpoint_state,
        "corpus_dirs": permission_preflight._configured_corpus_dirs(config),
        "pins": {var: str(config.get(var) or "") for var in _FINGERPRINT_PIN_VARS},
        "web_backend_override": str(config.get("_web_backend_override") or ""),
        "include_sources": str(config.get("INCLUDE_SOURCES") or ""),
        "amazon_domain": str(config.get("LAST30DAYS_AMAZON_DOMAIN") or ""),
        "exclude_sources": str(config.get("EXCLUDE_SOURCES") or ""),
        "trustpilot_no_browser": _cfg_or_env(trustpilot.NO_BROWSER_ENV),
        "telegram_sources": _cfg_or_env("TELEGRAM_SOURCES"),
        "xiaohongshu_api_base": str(config.get("XIAOHONGSHU_API_BASE") or ""),
        "native_search": _cfg_or_env("LAST30DAYS_NATIVE_SEARCH"),
        "claudecode": _cfg_or_env("CLAUDECODE"),
        "setup_complete": str(config.get("SETUP_COMPLETE") or ""),
        "reddit_sc_min_items": str(config.get("LAST30DAYS_REDDIT_SC_MIN_ITEMS") or ""),
        "memory_dir": str(config.get("LAST30DAYS_MEMORY_DIR") or ""),
        "library_context": str(config.get("LAST30DAYS_LIBRARY_CONTEXT") or ""),
        "x_cookie_access_denied": str(config.get("LAST30DAYS_X_COOKIE_ACCESS_DENIED") or ""),
        "browser_consent": str(config.get("BROWSER_CONSENT") or ""),
        "from_browser": str(config.get("FROM_BROWSER") or ""),
        "agentcookie": str(config.get("AGENTCOOKIE") or env.read_secret_env("AGENTCOOKIE") or ""),
        "x_api_opt_in": env.x_api_opt_in(),
        # The treg out-of-balance marker: a 402 writes it, recovery removes it.
        "treg_balance": treg.balance_marker_state(),
    }
    canonical = json.dumps(signals, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _report_shape_ok(report: Any) -> bool:
    """True when a cached report satisfies the render contract.

    Validates everything the renderers read unguarded: the required
    top-level keys exist (dict-valued where render calls ``.get`` on them),
    and every sources record is a dict carrying a known tier and a str
    status. Anything else is corrupt — treated as absent, never rendered.
    """
    if not isinstance(report, dict):
        return False
    if any(key not in report for key in _REQUIRED_REPORT_KEYS):
        return False
    if any(
        not isinstance(report[key], dict)
        for key in ("config", "setup", "permissions", "sources")
    ):
        return False
    sources = report["sources"]
    if not sources:
        return False
    for record in sources.values():
        if not isinstance(record, dict):
            return False
        if record.get("tier") not in GLYPHS:
            return False
        if not isinstance(record.get("status"), str):
            return False
    return True


_MAX_DOCTOR_CACHE_BYTES = 4 * 1024 * 1024


def _read_cache_text(path: Path) -> str:
    """Read the doctor cache file without following symlinks/FIFOs and with a size cap."""
    target = Path(path)
    if os.name == "posix":
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        fd = os.open(target, flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"Expected a regular cache file: {target}")
            if st.st_size > _MAX_DOCTOR_CACHE_BYTES:
                raise ValueError("Doctor cache exceeds size limit")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                data = stream.read(_MAX_DOCTOR_CACHE_BYTES + 1)
        finally:
            if fd != -1:
                os.close(fd)
        if len(data) > _MAX_DOCTOR_CACHE_BYTES:
            raise ValueError("Doctor cache exceeds size limit")
        return data.decode("utf-8")
    private_files._reject_symlink_or_nonregular(target)
    with target.open("rb") as stream:
        data = stream.read(_MAX_DOCTOR_CACHE_BYTES + 1)
    if len(data) > _MAX_DOCTOR_CACHE_BYTES:
        raise ValueError("Doctor cache exceeds size limit")
    return data.decode("utf-8")


def read_cached_report(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the cached report when present, well-formed, and within TTL.

    Any failure mode — unreadable file, invalid JSON, schema mismatch,
    config-fingerprint mismatch, wrong shape, bad or stale timestamp —
    returns None (cache treated as absent, never a crash).

    A served report is stamped with ``from_cache: True`` and
    ``generated_at`` (the cache write time) so consumers see staleness.
    """
    path = cache_path()
    if path is None:
        return None
    try:
        payload = json.loads(_read_cache_text(path))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("schema") != DOCTOR_CACHE_SCHEMA_VERSION:
        return None  # absent or mismatched schema stamp: treat as absent
    if payload.get("fingerprint") != _config_fingerprint(config):
        return None  # credentials/pins/opt-ins changed: cache is stale
    report = payload.get("report")
    if not _report_shape_ok(report):
        return None
    if not _is_fresh(payload.get("timestamp"), cache_ttl_seconds(config)):
        return None
    report["generated_at"] = payload.get("timestamp")
    report["from_cache"] = True
    return report


def _cache_secret_values(config: Dict[str, Any]) -> set[str]:
    secrets: set[str] = set()
    cfg = config or {}
    for var in _SECRET_CONFIG_VARS:
        value = cfg.get(var)
        if isinstance(value, str) and len(value) >= 4 and not proxy.is_sentinel(value):
            secrets.add(value)
    env_api_key = env.read_secret_env("LAST30DAYS_API_KEY")
    if isinstance(env_api_key, str) and len(env_api_key) >= 4 and not proxy.is_sentinel(env_api_key):
        secrets.add(env_api_key)
    for value in http.config_secret_values(cfg):
        if len(value) >= 4 and not proxy.is_sentinel(value):
            secrets.add(value)
    return secrets


def _write_cache(report: Dict[str, Any], config: Dict[str, Any]) -> bool:
    """Best-effort cache write; refuses to persist any secret value.

    Never fatal: any failure returns False after a one-line stderr warning
    (doctor's exit-0 contract is unaffected; only ``--cached`` reuse is).
    """
    try:
        path = cache_path()
        if path is None:
            return False
        payload = {
            "schema": DOCTOR_CACHE_SCHEMA_VERSION,
            "fingerprint": _config_fingerprint(config),
            "timestamp": report.get("generated_at")
            or datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "report": report,
        }
        raw = json.dumps(payload, indent=2, sort_keys=True)
        for value in _cache_secret_values(config):
            if value in raw:
                return False  # never write a cache containing a secret
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_files.replace_private_text(path, raw)
        return True
    except Exception as exc:
        sys.stderr.write(
            f"[last30days] WARNING: could not write doctor cache: "
            f"{type(exc).__name__}: {exc}\n"
        )
        sys.stderr.flush()
        return False


# ---------------------------------------------------------------------------
# Live probe (U5 / R6)
#
# When there is no fresh run to learn from (or on explicit --probe), doctor
# runs a BOUNDED live test so WORKING is verified, not guessed. Scope is
# deliberate: free HTTP endpoints + keyless CLIs only. Credit-gated /
# session-gated sources (x, tiktok, instagram, threads, ...) are NOT
# live-probed - a health check must never spend ScrapeCreators credits or trip
# auth rate limits; they stay UNVERIFIED with that noted. Every probe is capped
# by a per-source deadline so a single slow source (YouTube's 120s search) can
# never hang doctor.
# ---------------------------------------------------------------------------

# Free, keyless liveness endpoints (reachability check, tiny payload).
_HTTP_PROBE_URLS = {
    # Reddit's keyless floor as the lane asks it, built by the lane's own
    # module so the probe cannot drift from what the engine requests
    # (hand-copied URLs kept certifying endpoints the engine had abandoned,
    # last of them the anonymous site search). Brave discovery first; the
    # Arctic Shift /posts/ids hydration step follows in _PROBE_FOLLOW_UPS.
    "reddit": reddit_health.brave_probe_url(),
    "hackernews": "https://hn.algolia.com/api/v1/search?query=test&hitsPerPage=1",
    "polymarket": "https://gamma-api.polymarket.com/events?limit=1",
    "github": "https://api.github.com/rate_limit",
}

# Per-source exception to "a 4xx still means the endpoint responded". The
# keyless Reddit floor sends no credentials, so a 403/429 there is the host
# refusing this client (the exact failure the engine hits), not reachability.
_PROBE_BLOCKED_STATUSES = {"reddit": frozenset({403, 429})}

# Blocked statuses that mean "refused this probe right now", not "the source is
# down". A single unretried 429 reported a healthy source as NOT WORKING, so
# these get one retry and, if still refused, downgrade to unverified rather
# than a false outage. 403 stays hard: that is a real keyless block.
_PROBE_TRANSIENT_STATUSES = {"reddit": frozenset({429})}

# One retry only: the probe budget is the per-source deadline, and a source that
# rate-limits twice in a row is worth surfacing as unverified.
_PROBE_RETRY_DELAY_SECONDS = 2.0

# Probe with the identity the lane sends, or the probe measures the User-Agent
# rather than the endpoint (get_text sends http.BROWSER_USER_AGENT).
_PROBE_HEADERS = {
    "reddit": {
        "User-Agent": http.BROWSER_USER_AGENT,
        "Accept": "text/html",
    },
}

# Per-source body validators, run on a 2xx: None means the body is the page the
# lane parses, anything else is the reason it is not. A search engine answers a
# refused client with a 200 challenge page, so status alone reads it as working.
_PROBE_BODY_CHECKS: Dict[str, Callable[[str], Optional[str]]] = {
    "reddit": reddit_health.brave_probe_body,
}

# Steps probed after the first URL passes: (health path, label, url, headers,
# body check). Reddit's floor needs both discovery and hydration to serve.
_PROBE_FOLLOW_UPS: Dict[str, tuple] = {
    "reddit": (
        (
            "arctic", "Arctic Shift", reddit_health.arctic_probe_url(),
            {"User-Agent": http.USER_AGENT, "Accept": "application/json"},
            reddit_health.arctic_probe_body,
        ),
    ),
}
# The health path the first probe URL answers for.
_PROBE_HEALTH_PATH = {"reddit": ("brave", "Brave")}

DEFAULT_PROBE_TIMEOUT_SECONDS = 10


def probe_timeout_seconds(config: Dict[str, Any]) -> int:
    """Per-source probe deadline; process env > config > default 10s."""
    raw: Any = os.environ.get("LAST30DAYS_DOCTOR_PROBE_TIMEOUT")
    if raw is None:
        raw = (config or {}).get("LAST30DAYS_DOCTOR_PROBE_TIMEOUT")
    if raw is None or raw == "":
        return DEFAULT_PROBE_TIMEOUT_SECONDS
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_PROBE_TIMEOUT_SECONDS


def _probeable_sources() -> tuple:
    """Sources doctor will live-probe: free HTTP endpoints + keyless CLIs.

    github is HTTP-probed (its REST tier works without gh), so it is excluded
    from the CLI-probe path even though gh is in CLI_DEPENDENCIES.
    """
    cli_only = [s for s in CLI_DEPENDENCIES if s not in _HTTP_PROBE_URLS]
    return tuple(dict.fromkeys(list(_HTTP_PROBE_URLS) + cli_only))


def _http_ok(
    url: str,
    timeout: float,
    *,
    blocked_statuses: frozenset = frozenset(),
    headers: Optional[Dict[str, str]] = None,
    body_check: Optional[Callable[[str], Optional[str]]] = None,
    deadline_monotonic: Optional[float] = None,
) -> tuple:
    """Reachability check: a 4xx still means the endpoint responded; 5xx or a
    connection/timeout error means it did not.

    ``blocked_statuses`` names the per-source codes that mean "responded, but
    refused us" (Reddit's keyless 403/429) — those are a failure, not
    reachability. ``headers`` overrides the probe identity so a source can be
    probed with the same User-Agent its lane sends. ``body_check`` validates
    a 2xx body; a non-None reason fails the probe as blocked.
    """
    def _verdict(code: int) -> tuple:
        return code < 500 and code not in blocked_statuses, f"HTTP {code}"

    try:
        req = urllib.request.Request(
            url, headers=headers or {"User-Agent": "last30days-doctor"}
        )
        if deadline_monotonic is not None:
            from . import bounded_get

            code, body, error = bounded_get.get(
                req, timeout=timeout, deadline_monotonic=deadline_monotonic,
                read_body=body_check is not None, read_error_body=False,
            )
            if error is not None:
                return _verdict(error.code)
            if body_check is not None and code < 300:
                reason = body_check((body or b"").decode("utf-8", errors="replace"))
                if reason:
                    return False, f"HTTP {code} but blocked: {reason}"
            return _verdict(code)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200) or 200
            if body_check is not None and code < 300:
                text = resp.read().decode("utf-8", errors="replace")
                reason = body_check(text)
                if reason:
                    return False, f"HTTP {code} but blocked: {reason}"
            return _verdict(code)
    except urllib.error.HTTPError as exc:
        return _verdict(exc.code)
    except Exception as exc:
        from . import bounded_get

        if isinstance(exc, bounded_get.GetTimeout):
            return False, "probe exceeded deadline"
        return False, f"{type(exc).__name__}: {exc}"


def _transient_probe_detail(name: str, detail: str) -> bool:
    """True when ``detail`` is a status this source may refuse us transiently.

    ``_http_ok`` renders its verdict as ``HTTP {code}``; both live in this module,
    so matching that shape here keeps the retry rule next to the codes it covers.
    """
    transient = _PROBE_TRANSIENT_STATUSES.get(name)
    if not transient:
        return False
    return any(detail == f"HTTP {code}" for code in transient)


def _probe_url(
    name: str,
    url: str,
    timeout: float,
    deadline: float,
    *,
    headers: Optional[Dict[str, str]],
    body_check: Optional[Callable[[str], Optional[str]]],
) -> Dict[str, Any]:
    """One URL's probe verdict, with the per-source transient retry."""
    expired = {"ok": False, "detail": "probe exceeded deadline", "probed": True}
    probe_kwargs = {
        "blocked_statuses": _PROBE_BLOCKED_STATUSES.get(name, frozenset()),
        "headers": headers,
        "body_check": body_check,
        "deadline_monotonic": deadline,
    }
    ok, detail = _http_ok(url, timeout, **probe_kwargs)
    if time.monotonic() >= deadline or detail == "probe exceeded deadline":
        return expired
    if not ok and _transient_probe_detail(name, detail):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return expired
        if remaining <= _PROBE_RETRY_DELAY_SECONDS:
            return {
                "ok": False,
                "transient": True,
                "detail": f"{detail} (retry skipped: insufficient probe budget)",
                "probed": True,
            }
        time.sleep(_PROBE_RETRY_DELAY_SECONDS)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return expired
        ok, detail = _http_ok(url, remaining, **probe_kwargs)
        if time.monotonic() >= deadline or detail == "probe exceeded deadline":
            return expired
        if not ok and _transient_probe_detail(name, detail):
            return {
                "ok": False,
                "transient": True,
                "detail": f"{detail} (rate-limited twice; the lane retries with backoff)",
                "probed": True,
            }
    return {"ok": ok, "detail": detail, "probed": True}


def _record_probe_health(path: str, res: Dict[str, Any]) -> None:
    """A doctor re-probe is fresh evidence: a pass clears the path's skip and a
    403 records one (reddit_health persists both); a 429 stays in memory."""
    try:
        if res.get("ok"):
            reddit_health.record(path, reddit_health.OK, "doctor probe")
        elif res.get("transient"):
            reddit_health.record(path, reddit_health.THROTTLED, "doctor probe")
        elif "HTTP 403" in str(res.get("detail") or ""):
            reddit_health.record(path, reddit_health.BLOCKED, "doctor probe: HTTP 403")
    except Exception:
        pass


def _probe_source(name: str, config: Dict[str, Any], timeout: float) -> Optional[Dict[str, Any]]:
    if _is_excluded(name, env.exclude_sources(config)):
        return None
    deadline = time.monotonic() + timeout
    expired = {"ok": False, "detail": "probe exceeded deadline", "probed": True}
    if timeout <= 0:
        return expired
    url = _HTTP_PROBE_URLS.get(name)
    if url:
        res = _probe_url(
            name, url, timeout, deadline,
            headers=_PROBE_HEADERS.get(name), body_check=_PROBE_BODY_CHECKS.get(name),
        )
        first = _PROBE_HEALTH_PATH.get(name)
        if first:
            _record_probe_health(first[0], res)
        follow_ups = _PROBE_FOLLOW_UPS.get(name) or ()
        if (name == "reddit" and not res.get("ok")
                and not res.get("transient")
                and res.get("detail") != "probe exceeded deadline"):
            remaining = deadline - time.monotonic()
            if remaining > 0:
                listing = _probe_url(
                    name, reddit_health.arctic_listing_probe_url(), remaining, deadline,
                    headers={"User-Agent": http.USER_AGENT, "Accept": "application/json"},
                    body_check=reddit_health.arctic_probe_body,
                )
                if listing.get("ok") and listing.get("detail") == "HTTP 200":
                    return {
                        "ok": False,
                        "partial": True,
                        "detail": f"Brave: {res['detail']}; Arctic Shift listings reachable",
                        "probed": True,
                    }
        if not res.get("ok") or not follow_ups:
            return res
        details = [f"{first[1]} {res['detail']}" if first else res["detail"]]
        for path, label, step_url, headers, body_check in follow_ups:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return expired
            step = _probe_url(
                name, step_url, remaining, deadline, headers=headers, body_check=body_check,
            )
            _record_probe_health(path, step)
            if not step.get("ok"):
                return {**step, "detail": f"{label}: {step['detail']}"}
            details.append(f"{label} {step['detail']}")
        return {"ok": True, "detail": "; ".join(details), "probed": True}
    cli = CLI_DEPENDENCIES.get(name)
    if cli:
        try:
            probe = health.probe_dependency(cli, timeout=max(0, deadline - time.monotonic()))
            if time.monotonic() >= deadline:
                return expired
        except Exception as exc:
            return {"ok": False, "detail": f"{type(exc).__name__}: {exc}", "probed": True}
        return {"ok": bool(probe.ok), "detail": probe.detail, "probed": True}
    return None


def _probe_sources(config: Dict[str, Any], timeout: int) -> Dict[str, Dict[str, Any]]:
    """Probe the probeable sources concurrently, each capped at ``timeout``.

    A source that blows its deadline resolves to a probe-failure for that
    source only (never a hung command); other probes are unaffected. Sources
    sharing one CLI binary (e.g. youtube and podcasts sharing yt-dlp) run a
    single probe and share its result.
    """
    excluded = env.exclude_sources(config)
    names = tuple(
        name for name in _probeable_sources()
        if not _is_excluded(name, excluded) and not _cli_not_needed(name, config)
    )
    results: Dict[str, Dict[str, Any]] = {}
    cli_lead: Dict[str, str] = {}
    cli_aliases: Dict[str, List[str]] = {}
    to_submit: List[str] = []
    for name in names:
        if name not in _HTTP_PROBE_URLS and name in CLI_DEPENDENCIES:
            cli_name = CLI_DEPENDENCIES[name]
            if cli_name in cli_lead:
                cli_aliases.setdefault(cli_lead[cli_name], []).append(name)
                continue
            cli_lead[cli_name] = name
        to_submit.append(name)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(8, len(to_submit) or 1)
    ) as pool:
        futures = {
            name: pool.submit(_probe_source, name, config, timeout) for name in to_submit
        }
        for name, fut in futures.items():
            try:
                res = fut.result()
            except concurrent.futures.TimeoutError:
                res = {"ok": False, "detail": "probe exceeded deadline", "probed": True}
            except Exception as exc:
                res = {
                    "ok": False,
                    "detail": f"{type(exc).__name__}: {exc}",
                    "probed": True,
                }
            if res is not None:
                results[name] = res
                for alias in cli_aliases.get(name, ()):
                    results[alias] = dict(res)
    return results


def _apply_probe(report: Dict[str, Any], probe_results: Dict[str, Dict[str, Any]]) -> None:
    """Attach probe results and re-derive audit_state for probed sources."""
    for name, res in probe_results.items():
        record = (report.get("sources") or {}).get(name)
        if record is None:
            continue
        record["probe"] = res
        record["audit_state"] = audit_state(
            name, record, record.get("run_outcome"), res
        )


def run(
    config: Dict[str, Any],
    *,
    emit_json: bool = False,
    cached: bool = False,
    postmortem: bool = False,
    probe: bool = False,
) -> int:
    """Build (or serve the cached) doctor report and print it. Always exits 0
    (reporting problems is a successful run).

    ``postmortem=True`` reads the last run's per-source outcomes (any age) and
    reports what broke, instead of predicting config health.
    ``probe=True`` (or no fresh run) runs a bounded live probe (U5) so WORKING
    is verified, not guessed.
    ``cached=True`` serves the stored report within the TTL; stale, absent,
    corrupt, schema-mismatched, or fingerprint-mismatched caches fall
    through to a live run that rewrites the cache — as does ANY exception
    raised while serving the cache (never-crash contract, KTD 8).
    ``cached=False`` (explicit ``doctor``) always runs live and refreshes.
    """
    if postmortem:
        pm = build_postmortem(config)
        if emit_json:
            print(json.dumps(pm, indent=2, sort_keys=True))
        else:
            print(render_postmortem_text(pm), end="")
        return 0

    def _emit(report: Dict[str, Any]) -> None:
        if emit_json:
            # generated_at/from_cache ride the report dict, so they appear
            # at the JSON top level for free.
            print(render_json(report))
        else:
            # The cache-status line is printed here (run() owns this print)
            # because render_text's header belongs to the render layer, not
            # the cache layer.
            origin = "cached" if report.get("from_cache") else "live"
            print(render_text(report), end="")
            print(f"generated: {report.get('generated_at')} ({origin})")

    if cached:
        try:
            cached_report = read_cached_report(config)
            if cached_report is not None:
                _emit(cached_report)
                return 0
        except Exception:
            # Belt-and-suspenders for shapes the validator misses: any
            # failure serving the cache falls through to a live run.
            pass
    report = build_report(config)
    if not cached:
        # An explicit doctor is how a user asks for a fresh look: the report
        # above still shows a cached grok audit failure, and dropping it here
        # makes the next run re-audit the build.
        try:
            from . import grok_audit

            grok_audit.clear_failed()
        except Exception:
            pass
        # Same for Reddit's path skips: a doctor run is how a user says "try
        # that path again". The rows above keep showing what was skipped.
        try:
            _mark_reddit_skips_cleared(report, reddit_health.clear())
        except Exception:
            pass
    report["generated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    report["from_cache"] = False

    # U5: verify WORKING with a bounded live probe when asked (--probe) or when
    # there is no fresh run to learn from ("if no recent runs, run a live
    # test"). Scoped to free/CLI sources; credit-gated sources stay UNVERIFIED.
    fresh_run = bool((report.get("run_evidence") or {}).get("fresh"))
    if probe or not fresh_run:
        timeout = probe_timeout_seconds(config)
        excluded = env.exclude_sources(config)
        probeable = tuple(
            name for name in _probeable_sources()
            if not _is_excluded(name, excluded) and not _cli_not_needed(name, config)
        )
        sys.stderr.write(
            f"[last30days] doctor live probe: checking {len(probeable)} free/CLI "
            f"sources ({timeout}s each; no credit-gated sources - x/tiktok/"
            f"instagram/threads stay unverified)\n"
        )
        sys.stderr.flush()
        try:
            probe_results = _probe_sources(config, timeout)
        except Exception:
            probe_results = {}
        _apply_probe(report, probe_results)
        report["mode"] = "probe"
        report["probe"] = {"ran": True, "timeout": timeout, "sources": list(probeable)}

    _write_cache(report, config)
    _emit(report)
    return 0
