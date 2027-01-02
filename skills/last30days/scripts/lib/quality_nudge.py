"""Post-research quality score and upgrade nudge.

Computes a quality score based on the non-blocking core sources and builds
a nudge message describing what the user missed and how to fix it.

Fix text comes from ``lib.prescriptions`` (the single remediation
vocabulary shared with the doctor command, KTD 7); only the trigger
logic and the message framing live here.
"""

from contextlib import contextmanager
from datetime import date
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from typing import Iterator, List, Mapping, Optional

from . import env, health, http, prescriptions, private_files, subproc, x_envelope


CORE_SOURCES = ["hn", "polymarket", "x", "youtube", "reddit"]

SOURCE_LABELS = {
    "hn": "Hacker News",
    "polymarket": "Polymarket",
    "x": "X/Twitter",
    "youtube": "YouTube",
    "reddit": "Reddit",
}


def _is_x_active(config: dict, research_results: dict) -> bool:
    """Check if X source is active (has credentials AND didn't error)."""
    if "x" in (research_results.get("active_sources") or []):
        return not bool(research_results.get("x_error"))
    has_creds = _has_x_credentials(config)
    if not has_creds:
        return False
    if research_results.get("x_error"):
        return False
    return True


def _has_x_credentials(config: dict) -> bool:
    """Return True when any X/Twitter source credential is configured.

    ``X_BEARER_TOKEN`` counts where the xapi backend can actually run: an
    official-only host (it heads the auto chain there) or an explicit xapi
    pin. An ambient bearer on any other host is not a configured X source,
    so nothing changes there.
    """
    if (
        config.get("AUTH_TOKEN")
        or config.get("XAI_API_KEY")
        or config.get("XQUIK_API_KEY")
    ):
        return True
    if config.get("X_BEARER_TOKEN"):
        return "xapi" in env.x_auto_chain(config) or env.x_backend_pin(config) == "xapi"
    return False


def _x_error_prescription(config: dict, research_results: dict) -> prescriptions.Prescription:
    """The fix for a configured X that errored, routed through the X policy.

    The pipeline stamps the failed backend into ``x_error`` or
    ``x_degraded_error``, sometimes behind a simplified-query retry label.
    Use that runtime provenance before the host policy.
    """
    message = str(research_results.get("x_error") or research_results.get("x_degraded_error") or "")
    if message.startswith(x_envelope.DETAIL_NOT_PASSED):
        return prescriptions.for_x(config, "connector_missing")
    backend_error = message.removeprefix("Simplified-query retry failed: ")
    backend_error = backend_error.removeprefix("All X backends failed — ")
    if backend_error.startswith("X served via "):
        served_backend, separator, origin_error = backend_error.removeprefix("X served via ").partition(" after ")
        if separator:
            backend_error = origin_error.split(f"; {served_backend}", 1)[0]
    if backend_error.startswith("xai:"):
        state = http.classify_failure(message=backend_error)
        if state == health.PAYMENT_REQUIRED:
            failure = "xai_payment_required"
        elif state == health.RATE_LIMITED:
            failure = "xai_rate_limited"
        elif state == health.TIMEOUT:
            failure = "xai_timeout"
        elif state == health.AUTH_FAILED or "model" in backend_error.lower():
            failure = "xai_error"
        else:
            failure = "xai_unavailable"
        return prescriptions.for_x(config, failure)
    failure = "cookies_expired"
    if env.x_policy(config).hint_namespace == "official":
        if http.classify_failure(message=message) == health.PAYMENT_REQUIRED:
            failure = "payment_required"
    return prescriptions.for_x(config, failure)


def _has_ytdlp() -> bool:
    """Return True when the local/free YouTube lane is available."""
    try:
        from . import youtube_yt
        return bool(youtube_yt.is_ytdlp_installed())
    except Exception:
        return False


def _youtube_returned_data(research_results: dict) -> bool:
    """Return True when YouTube produced usable items through any provider."""
    videos = int(research_results.get("youtube_videos_count") or 0)
    transcripts = int(research_results.get("youtube_transcripts_count") or 0)
    return videos > 0 or transcripts > 0


def _is_youtube_active(config: dict, research_results: dict, *, has_ytdlp: bool) -> bool:
    """Check if YouTube source is active (yt-dlp installed)."""
    if not has_ytdlp:
        return False
    if research_results.get("youtube_error"):
        return False
    return True


DEFAULT_DEGRADED_TRANSCRIPT_THRESHOLD = 0.5


def _is_youtube_degraded(research_results: dict, threshold: float) -> bool:
    """YouTube is degraded when videos were returned but the transcript-fetch
    ratio is below threshold. The canonical cause is a stale yt-dlp binary -
    YouTube's caption format changes frequently and old binaries silently fail
    every transcript while the search itself still succeeds.

    Captions-disabled videos are subtracted from the denominator: an uploader
    who turned off captions can never produce a transcript, so counting that
    video toward "fetch failures" produces false positives. A single
    captions-disabled video in a small result set was tripping the nudge.

    When actual fetch outcomes are available, they take precedence over the
    post-pruning ratio: the report counts only see items that survived
    freshness/relevance pruning, so a run where every transcript fetch
    succeeded but the fetched videos were later pruned looks identical to a
    stale-binary run (#531). Zero failures across attempted fetches proves
    the binary works - don't flag.
    """
    videos = int(research_results.get("youtube_videos_count") or 0)
    transcripts = int(research_results.get("youtube_transcripts_count") or 0)
    captions_disabled = int(research_results.get("youtube_captions_disabled_count") or 0)
    if videos <= 0:
        return False
    fetch_attempts = int(research_results.get("youtube_transcript_fetch_attempts") or 0)
    fetch_failures = int(research_results.get("youtube_transcript_fetch_failures") or 0)
    if fetch_attempts > 0 and fetch_failures == 0:
        return False
    # Only an explicit skip counts. A recorded target of 0 with no attempts
    # is also what ScrapeCreators search and backfill leave behind when they
    # fetch and fail without writing those counters.
    if (
        int(research_results.get("youtube_transcript_skipped") or 0) > 0
        and fetch_attempts <= 0
    ):
        return False
    eligible = videos - captions_disabled
    if eligible <= 0:
        return False
    target = int(research_results.get("youtube_transcript_target") or 0)
    expected = min(target, eligible) if target > 0 else eligible
    return (transcripts / expected) < threshold


def _youtube_bot_check_text(research_results: dict, *, has_sc: bool) -> str:
    """The degraded-YouTube line when yt-dlp hit a YouTube bot check.

    A bot check is YouTube refusing this network, so upgrading yt-dlp cannot
    help; name the two fixes that do."""
    videos = int(research_results.get("youtube_videos_count") or 0)
    transcripts = int(research_results.get("youtube_transcripts_count") or 0)
    rescued = int(research_results.get("youtube_sc_rescued") or 0)
    if rescued:
        rescue = f"ScrapeCreators rescued {rescued} of them. "
    elif has_sc:
        rescue = "ScrapeCreators rescued none of them. "
    else:
        rescue = ""
    fixes = "route yt-dlp through a residential host with LAST30DAYS_YOUTUBE_SSH_HOST"
    if not has_sc:
        fixes += (
            ", or add SCRAPECREATORS_API_KEY for the ScrapeCreators transcript "
            "fallback"
        )
    return (
        f"YouTube returned {videos} videos and {transcripts} transcripts: "
        "YouTube bot-checked yt-dlp on this network. "
        f"{rescue}This is a bot check, not a stale yt-dlp, so upgrading it "
        f"won't help. To get more transcripts, {fixes}."
    )


def _instagram_bonus_outcome(config: dict, research_results: dict) -> str | None:
    """Return the bonus-source outcome for Instagram, or None when not applicable.

    Returns:
        ``"errored"``  — SC is configured, the source ran, and it returned an error
                         (e.g. HTTP 404 from the ScrapeCreators endpoint).
        ``"no_items"`` — SC is configured, the source ran with no error, but returned
                         zero items (endpoint was live but had nothing for the query).
        ``None``       — SC not configured, source excluded, or source not run this
                         invocation.
    """
    if not config.get("SCRAPECREATORS_API_KEY"):
        return None
    excluded = {
        s.strip().lower()
        for s in (config.get("EXCLUDE_SOURCES") or "").split(",")
        if s.strip()
    }
    included = {
        s.strip().lower()
        for s in (config.get("INCLUDE_SOURCES") or "").split(",")
        if s.strip()
    }
    if "instagram" in excluded or (included and "instagram" not in included):
        return None
    count = research_results.get("instagram_items_count")
    if count is None:
        return None
    if int(count) == 0:
        if research_results.get("instagram_error"):
            return "errored"
        return "no_items"
    return None


def compute_quality_score(config: dict, research_results: dict) -> dict:
    """Compute research quality score from the non-blocking core sources.

    Args:
        config: Configuration dict from env.get_config()
        research_results: Dict with keys like x_error, youtube_error,
            reddit_error reflecting what happened this run. Optional keys
            ``youtube_videos_count`` and ``youtube_transcripts_count`` enable
            degraded-YouTube detection (transcript-fetch ratio below threshold,
            or fallback/provider data returned without local yt-dlp).
            Optional keys ``instagram_items_count`` and ``instagram_error``
            enable failed/no-items detection for the bonus Instagram source.
            ``x_degraded_error``
            carries a failed xAI lane when another backend served X items.

    Returns:
        {
            "score_pct": 0-100,
            "core_active": ["hn", "polymarket", ...],
            "core_missing": ["youtube"],
            "core_errored": [],          # configured but errored at top level
            "core_degraded": [],         # configured and returned items but quality below threshold
            "bonus_errored": [],         # bonus sources (Instagram, etc.) configured but failed or returned no items
            "nudge_text": "..." or None if all sources healthy
        }
    """
    core_active: List[str] = []
    core_missing: List[str] = []
    core_errored: List[str] = []
    core_degraded: List[str] = []
    bonus_errored: List[str] = []

    core_active.append("hn")
    core_active.append("polymarket")
    core_active.append("reddit")

    optional_omitted: List[str] = []
    x_configured = _has_x_credentials(config) or (
        "x" in (research_results.get("active_sources") or [])
    )
    if _is_x_active(config, research_results):
        core_active.append("x")
        if research_results.get("x_degraded_error"):
            core_degraded.append("x")
    elif x_configured and research_results.get("x_error"):
        core_missing.append("x")
        core_errored.append("x")
    else:
        optional_omitted.append("x")

    has_ytdlp = _has_ytdlp()
    yt_active = _is_youtube_active(config, research_results, has_ytdlp=has_ytdlp)
    youtube_returned_data = _youtube_returned_data(research_results)
    if yt_active:
        core_active.append("youtube")
        threshold = float(config.get("DEGRADED_TRANSCRIPT_THRESHOLD") or DEFAULT_DEGRADED_TRANSCRIPT_THRESHOLD)
        if _is_youtube_degraded(research_results, threshold):
            core_degraded.append("youtube")
    elif youtube_returned_data and not research_results.get("youtube_error"):
        core_active.append("youtube")
        core_degraded.append("youtube")
    else:
        core_missing.append("youtube")
        if has_ytdlp and research_results.get("youtube_error"):
            core_errored.append("youtube")

    _ig_outcome = _instagram_bonus_outcome(config, research_results)
    if _ig_outcome == "errored":
        bonus_errored.append("instagram:failed")
    elif _ig_outcome == "no_items":
        bonus_errored.append("instagram:no_items")

    scored_source_count = len(CORE_SOURCES) - len(optional_omitted)
    score_pct = int(len(core_active) / scored_source_count * 100)

    has_sc = bool(config.get("SCRAPECREATORS_API_KEY"))
    active_sources = research_results.get("active_sources") or []
    x_fix = _x_error_prescription(config, research_results) if "x" in core_errored or "x" in core_degraded else None
    nudge_text = _build_nudge_text(
        core_missing,
        core_errored,
        core_degraded,
        research_results,
        has_sc=has_sc,
        active_sources=active_sources,
        bonus_errored=bonus_errored,
        has_ytdlp=has_ytdlp,
        core_total=scored_source_count,
        x_fix=x_fix,
        suggest_threads=(
            not has_sc and "threads" not in env.exclude_sources(config)
            and env.is_threads_available(config)
        ),
        suggest_youtube_comments=(
            not env.is_youtube_comments_available(
                config, ytdlp_installed=has_ytdlp
            )
            and "youtube_comments" not in env.exclude_sources(config)
        ),
    ) if (core_missing or core_degraded or bonus_errored) else None

    return {
        "score_pct": score_pct,
        "core_active": core_active,
        "core_missing": core_missing,
        "core_errored": core_errored,
        "core_degraded": core_degraded,
        "bonus_errored": bonus_errored,
        "nudge_text": nudge_text,
    }


def _build_nudge_text(
    core_missing: List[str],
    core_errored: List[str],
    core_degraded: List[str] = None,
    research_results: dict = None,
    has_sc: bool = False,
    active_sources: list = None,
    bonus_errored: List[str] = None,
    has_ytdlp: bool = False,
    core_total: int | None = None,
    x_fix: Optional[prescriptions.Prescription] = None,
    suggest_youtube_comments: bool = False,
    suggest_threads: bool = False,
) -> str:
    """Build human-readable nudge text describing what was missed or degraded.

    Prioritizes free suggestions. Optionally mentions bonus sources
    (TikTok, Instagram, Threads, Pinterest) if ScrapeCreators key is configured.
    YouTube comments are only listed when the opt-in can actually enable them:
    not already available through yt-dlp or INCLUDE_SOURCES, and not switched
    off with EXCLUDE_SOURCES.
    """
    lines: List[str] = []
    core_degraded = core_degraded or []
    bonus_errored = bonus_errored or []
    research_results = research_results or {}

    missed_parts: List[str] = []
    for src in core_missing:
        label = SOURCE_LABELS[src]
        if src in core_errored:
            missed_parts.append(f"{label} (errored this run)")
        else:
            missed_parts.append(label)

    effective_total = core_total if core_total is not None else len(CORE_SOURCES)
    active_count = effective_total - len(core_missing)
    lines.append(f"Research quality: {active_count}/{effective_total} core sources.")
    if missed_parts:
        lines.append(f"Missing: {', '.join(missed_parts)}.")
    if core_degraded:
        degraded_labels = ", ".join(SOURCE_LABELS[s] for s in core_degraded)
        lines.append(f"Degraded: {degraded_labels}.")
    if bonus_errored:
        failed_sources = []
        unavailable_sources = []
        silent_sources = []
        for s in bonus_errored:
            if s == "instagram:failed":
                failed_sources.append("Instagram")
            elif s == "instagram:no_items":
                unavailable_sources.append("Instagram")
            else:
                silent_sources.append(s.capitalize())
        if failed_sources:
            lines.append(f"Bonus source failed: {', '.join(failed_sources)}.")
        if unavailable_sources:
            lines.append(f"Bonus source unavailable: {', '.join(unavailable_sources)}.")
        if silent_sources:
            lines.append(f"Bonus source silent: {', '.join(silent_sources)}.")
    lines.append("")

    free_suggestions: List[str] = []

    if "x" in core_missing and "x" in core_errored:
        if x_fix is None:
            x_fix = prescriptions.get("x", "cookies_expired")
        free_suggestions.append(f"X/Twitter errored - {x_fix.fix_nl}.")

    if "x" in core_degraded:
        if x_fix is None:
            x_fix = prescriptions.get("x", "cookies_expired")
        free_suggestions.append(f"X/Twitter used a backup - {x_fix.fix_nl}.")

    if "youtube" in core_missing:
        if "youtube" in core_errored:
            yt_error = str(research_results.get("youtube_error") or "").strip()
            if http.classify_failure(message=yt_error) == health.TIMEOUT:
                free_suggestions.append(
                    f"YouTube timed out ({yt_error}) - this is a timeout, "
                    "not a stale yt-dlp, so updating it won't help."
                )
            else:
                yt_fix = prescriptions.get("youtube", "ytdlp_stale")
                free_suggestions.append(
                    f"YouTube errored - update yt-dlp: {yt_fix.fix_cli}"
                )
        else:
            yt_fix = prescriptions.get("youtube", "ytdlp_missing")
            free_suggestions.append(
                "YouTube: video transcripts with key moments - often the deepest "
                f"explanations on any topic. Install yt-dlp: {yt_fix.fix_cli} (free)"
            )

    if "youtube" in core_degraded:
        videos = int(research_results.get("youtube_videos_count") or 0)
        transcripts = int(research_results.get("youtube_transcripts_count") or 0)
        captions_disabled = int(research_results.get("youtube_captions_disabled_count") or 0)
        if not has_ytdlp and _youtube_returned_data(research_results):
            install = prescriptions.get("youtube", "ytdlp_missing")
            scoop_install = install.alt_cli[0] if len(install.alt_cli) > 0 else install.fix_cli
            pip_install = install.alt_cli[1] if len(install.alt_cli) > 1 else scoop_install
            free_suggestions.append(
                f"YouTube returned {videos} videos and {transcripts} transcripts "
                "through a fallback/provider path, but local yt-dlp is not "
                "installed. Install yt-dlp to enable the free local YouTube lane "
                f"and reduce reliance on fallback providers: {install.fix_cli} "
                f"(macOS), {scoop_install} (Windows), or {pip_install}."
            )
        elif int(research_results.get("youtube_bot_checked") or 0) > 0:
            free_suggestions.append(
                _youtube_bot_check_text(research_results, has_sc=has_sc)
            )
        else:
            captions_note = ""
            if captions_disabled > 0:
                captions_note = (
                    f" ({captions_disabled} of those had captions disabled by the "
                    "uploader, which is a separate cause and not fixable on your end)"
                )
            update = prescriptions.get("youtube", "ytdlp_stale")
            scoop_update = update.alt_cli[0] if len(update.alt_cli) > 0 else update.fix_cli
            pip_update = update.alt_cli[1] if len(update.alt_cli) > 1 else scoop_update
            free_suggestions.append(
                f"YouTube returned {videos} videos but only {transcripts} transcripts "
                f"captured{captions_note}. The most common remaining cause is a stale "
                "yt-dlp binary - YouTube's caption format changes frequently and old "
                "binaries silently fail every transcript. Update via your package "
                f"manager: {scoop_update} (Windows), {update.fix_cli} (macOS), "
                f"or {pip_update}."
            )

    if "instagram:failed" in bonus_errored or "instagram:no_items" in bonus_errored:
        free_suggestions.append(
            "Instagram returned 0 reels despite SC being configured. SC's "
            "v2 reels endpoint wraps Google Search and 500's frequently on "
            "multi-token queries. The skill now retries with hashtag-form "
            "automatically; if zero items still appear, the topic may have "
            "no reel coverage on Instagram. Try a single-word topic like "
            "the most distinctive noun in your query."
        )

    if suggest_threads and "threads" not in (active_sources or []):
        free_suggestions.append("Add threads to INCLUDE_SOURCES to enable Threads search.")
    if has_sc:
        bonus_hints = []
        if "threads" not in (active_sources or []):
            bonus_hints.append("Threads")
        if "pinterest" not in (active_sources or []):
            bonus_hints.append("Pinterest")
        if suggest_youtube_comments:
            bonus_hints.append("YouTube comments")
        if bonus_hints:
            free_suggestions.append(
                f"Your SC key also powers {', '.join(bonus_hints)}. "
                "Add them to INCLUDE_SOURCES in your .env to enable."
            )

    if free_suggestions:
        lines.append("Free fixes:")
        for s in free_suggestions:
            lines.append(f"  - {s}")
        lines.append("")

    if not has_sc:
        lines.append(
            "Bonus: TikTok and Instagram are available with a free "
            "ScrapeCreators key at scrapecreators.com (no affiliation)."
        )
    else:
        lines.append("last30days has no affiliation with any API provider.")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# One-time post-value GitHub star prompt (T3 Code / Orca pattern)
# ---------------------------------------------------------------------------

STAR_PROMPT_REPO = "mvanhorn/last30days-skill"
STAR_PROMPT_URL = f"https://github.com/{STAR_PROMPT_REPO}"
STAR_PROMPT_FILENAME = "star-prompt.json"
STAR_PROMPT_LOCK_FILENAME = ".star-prompt.lock"
STAR_PROMPT_SCHEMA_VERSION = 1
STAR_PROMPT_MIN_RUNS = 3
STAR_PROMPT_MIN_ACTIVE_SOURCES = 3
STAR_PROMPT_MIN_ITEMS = 10
STAR_PROMPT_MAX_STATE_BYTES = 4096
STAR_PROMPT_LOCK_ATTEMPTS = 5
STAR_PROMPT_LOCK_SLEEP_S = 0.05

INTERACTIVE_STAR_PROMPT_HOST_ENV_VARS = (
    "CURSOR_AGENT",
    "CURSOR_TRACE_ID",
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "T3CODE_THREAD_ID",
    "OPENCLAW_SESSION_ID",
    "OPENCLAW_AGENT",
    "GEMINI_CLI",
    "HERMES_SESSION_ID",
    "HERMES_AGENT",
    "OPENCODE",
    "OPENCODE_SESSION_ID",
)

_FALSEY_HOST_MARKER_VALUES = frozenset({"0", "false", "no", "off"})

_GITHUB_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_HTTP_STATUS_RE = re.compile(r"^HTTP/[0-9.]+\s+(\d{3})\b")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class _StarPromptLockBusy(OSError):
    """Raised when the star-prompt lock cannot be acquired within its bound."""


def _star_prompt_state_path(config_dir: Path | None) -> Path | None:
    if config_dir is None:
        return None
    return config_dir / STAR_PROMPT_FILENAME


def _validate_dir_chain_before_create(target_dir: Path) -> Path:
    """Validate existing ancestors before creating any directory or lock file."""
    is_junction = getattr(os.path, "isjunction", None)
    probe = target_dir if target_dir.is_absolute() else (Path.cwd() / target_dir)
    # Check target_dir and every existing ancestor for symlinks/junctions.
    existing_ancestor: Path | None = None
    for candidate in (probe, *probe.parents):
        if is_junction is not None and is_junction(candidate):
            raise OSError(f"Refusing to traverse junction directory: {candidate}")
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            if os.name != "posix":
                raise OSError(f"Refusing to traverse symlink directory: {candidate}")
        elif not stat.S_ISDIR(st.st_mode):
            raise OSError(f"Expected a directory ancestor: {candidate}")
        if existing_ancestor is None:
            existing_ancestor = candidate
    if os.name == "posix" and existing_ancestor is not None:
        private_files._resolve_trusted_parent_dir(existing_ancestor)
    return probe


@contextmanager
def _star_prompt_lock(config_dir: Path) -> Iterator[None]:
    """Bounded cross-process lock for star-prompt state updates."""
    validated_dir = _validate_dir_chain_before_create(config_dir)
    validated_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        trusted_parent = private_files._resolve_trusted_parent_dir(validated_dir)
        lock_path = trusted_parent / STAR_PROMPT_LOCK_FILENAME
    else:
        lock_path = validated_dir / STAR_PROMPT_LOCK_FILENAME
    private_files._reject_symlink_or_nonregular(lock_path)

    flags = (
        os.O_CREAT
        | os.O_RDWR
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    fd = os.open(lock_path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"Expected a regular lock file: {lock_path}")
        if os.name == "posix":
            import fcntl

            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            acquired = False
            for attempt in range(STAR_PROMPT_LOCK_ATTEMPTS):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if attempt + 1 < STAR_PROMPT_LOCK_ATTEMPTS:
                        time.sleep(STAR_PROMPT_LOCK_SLEEP_S)
            if not acquired:
                raise _StarPromptLockBusy(f"Star prompt lock busy: {lock_path}")
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        else:
            import msvcrt

            acquired = False
            for attempt in range(STAR_PROMPT_LOCK_ATTEMPTS):
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if attempt + 1 < STAR_PROMPT_LOCK_ATTEMPTS:
                        time.sleep(STAR_PROMPT_LOCK_SLEEP_S)
            if not acquired:
                raise _StarPromptLockBusy(f"Star prompt lock busy: {lock_path}")
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def _validate_iso_date(value: object) -> bool:
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _read_star_prompt_state(path: Path) -> tuple[dict | None, bool]:
    """Read and validate star-prompt state. Returns (state_or_none, ok).

    Missing file returns (None, True). Symlinks, junctions, oversized files,
    malformed JSON, or invalid schema return (None, False) so callers fail
    closed rather than resetting damaged state into a fresh offer.
    """
    try:
        _validate_dir_chain_before_create(path.parent)
        private_files._reject_symlink_or_nonregular(path)
    except OSError:
        return None, False

    if not path.exists():
        return None, True

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, True
    except OSError:
        return None, False

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > STAR_PROMPT_MAX_STATE_BYTES:
            return None, False
        raw_bytes = os.read(fd, STAR_PROMPT_MAX_STATE_BYTES + 1)
    except OSError:
        return None, False
    finally:
        os.close(fd)

    if len(raw_bytes) > STAR_PROMPT_MAX_STATE_BYTES:
        return None, False

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, False

    if not isinstance(payload, dict):
        return None, False
    version = payload.get("version")
    if type(version) is not int or version != STAR_PROMPT_SCHEMA_VERSION:
        return None, False
    runs = payload.get("runs")
    if type(runs) is not int or runs < 0:
        return None, False
    dismissed = payload.get("dismissed")
    if type(dismissed) is not bool:
        return None, False
    first_run_date = payload.get("first_run_date")
    if first_run_date is not None and not _validate_iso_date(first_run_date):
        return None, False
    if runs > 0 and first_run_date is None:
        return None, False

    return {
        "version": STAR_PROMPT_SCHEMA_VERSION,
        "runs": runs,
        "first_run_date": first_run_date,
        "dismissed": dismissed,
    }, True


def _write_star_prompt_state(path: Path, state: dict) -> bool:
    try:
        validated_dir = _validate_dir_chain_before_create(path.parent)
        validated_dir.mkdir(parents=True, exist_ok=True)
        private_files.replace_private_text(
            validated_dir / path.name,
            json.dumps(state, indent=2, sort_keys=True) + "\n",
        )
        return True
    except OSError:
        return False


def _is_active_host_marker(value: str | None) -> bool:
    stripped = str(value or "").strip()
    return bool(stripped) and stripped.lower() not in _FALSEY_HOST_MARKER_VALUES


def _has_interactive_signal(
    environ: Mapping[str, str] | None = None,
    *,
    args: object | None = None,
) -> bool:
    """Require a recognized interactive agent host or a terminal TTY.

    Piped stdin with a TTY stdout is accepted only for explicit ``--plan -``
    runs so redirected shell pipelines and unmarked automation stay suppressed.
    """
    source = os.environ if environ is None else environ
    if env.agent_host_signal(source):
        return True
    for name in INTERACTIVE_STAR_PROMPT_HOST_ENV_VARS:
        if _is_active_host_marker(source.get(name)):
            return True
    try:
        stdin_tty = bool(sys.stdin.isatty())
        stdout_tty = bool(sys.stdout.isatty())
    except Exception:
        return False
    if stdin_tty and stdout_tty:
        return True
    if stdout_tty and getattr(args, "plan", None) == "-":
        return True
    return False


def format_star_offer_checklist_line(star_offer: str | None) -> str | None:
    """Format a validated STAR_OFFER marker into one stdout checklist bullet."""
    if not isinstance(star_offer, str):
        return None
    stripped = star_offer.strip()
    if stripped == "[last30days] STAR_OFFER: link_only":
        return (
            "• STAR_OFFER: link_only (see references/followups.md): if no deferred "
            "onboarding is pending, finish the report, footer, and invitation unchanged, "
            f"then add one short line: Enjoying /last30days? Star it on GitHub: {STAR_PROMPT_URL} "
            "(shown once; set LAST30DAYS_NO_STAR_PROMPT=1 to disable)."
        )
    prefix = "[last30days] STAR_OFFER: gh_ready:"
    if stripped.startswith(prefix):
        login = stripped[len(prefix):]
        if _GITHUB_LOGIN_RE.fullmatch(login):
            return (
                f"• STAR_OFFER: gh_ready:{login} (see references/followups.md): if no deferred "
                "onboarding is pending, finish the report, footer, and invitation unchanged, "
                "then follow the modal, non-modal, and explicit-confirmation rules in "
                f"references/followups.md for {STAR_PROMPT_REPO} as @{login} "
                f'(run --star-repo --expected-login "{login}" only after explicit confirmation; '
                f"non-modal hosts show {STAR_PROMPT_URL})."
            )
    return None


def _is_non_interactive_host_env(
    config: dict | None,
    environ: Mapping[str, str] | None = None,
    *,
    args: object | None = None,
) -> bool:
    source = os.environ if environ is None else environ
    if env.star_prompt_disabled(config, source):
        return True
    if env.report_checklist_disabled(source):
        return True
    if env._truthy(source.get(env.SCHEDULED_RUN_VAR)):
        return True
    if env.is_grok_bot_host(config, source):
        return True
    if env._truthy(source.get("CI")) or env._truthy(source.get("GITHUB_ACTIONS")):
        return True
    if not _has_interactive_signal(source, args=args):
        return True
    return False


def is_star_prompt_eligible(
    args: object | None,
    config: dict | None,
    *,
    is_preflight: bool = False,
    config_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Shared eligibility predicate for both --preflight and post-render runtime."""
    target_dir = env.CONFIG_DIR if config_dir is None else config_dir
    if target_dir is None:
        return False
    source = os.environ if environ is None else environ
    if _is_non_interactive_host_env(config, source, args=args):
        return False
    if args is not None:
        if getattr(args, "mock", False):
            return False
        if getattr(args, "record_fixtures", None):
            return False
        if getattr(args, "cached_report", False):
            return False
        if getattr(args, "discover", None) is not None:
            return False
        if getattr(args, "hiring_signals", False):
            return False
        if getattr(args, "no_research_persistence", False):
            return False
        if getattr(args, "output", None):
            return False
        emit = getattr(args, "emit", "compact")
        if is_preflight:
            # --preflight --emit=json formats preflight JSON, not research JSON.
            if emit not in {"compact", "json"}:
                return False
        elif emit != "compact":
            return False
    return True


def would_write_star_prompt_state(
    config: dict | None,
    *,
    args: object | None = None,
    is_preflight: bool = False,
    config_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Side-effect-free check for --preflight: True if a run may update star-prompt.json."""
    target_dir = env.CONFIG_DIR if config_dir is None else config_dir
    if not is_star_prompt_eligible(
        args, config, is_preflight=is_preflight, config_dir=target_dir, environ=environ,
    ):
        return False
    path = _star_prompt_state_path(target_dir)
    if path is None:
        return False
    state, ok = _read_star_prompt_state(path)
    if not ok:
        return False
    if state is not None and state.get("dismissed"):
        return False
    return True


def can_probe_github_star(environ: Mapping[str, str] | None = None) -> bool:
    """True when a personal github.com gh CLI is eligible for the read-only star check."""
    gh_bin, gh_env = _gh_env_for_star_check(environ)
    return bool(gh_bin and gh_env is not None)


def _gh_env_for_star_check(
    environ: Mapping[str, str] | None = None,
) -> tuple[str | None, dict[str, str] | None]:
    """Resolve personal github.com gh CLI executable and clean subprocess env.

    Skips when GH_TOKEN / GITHUB_TOKEN env overrides are set (often automation
    or CI credentials) or when GH_HOST targets a non-github.com host.
    """
    source = os.environ if environ is None else environ
    if (source.get("GH_TOKEN") or "").strip() or (source.get("GITHUB_TOKEN") or "").strip():
        return None, None
    gh_host = (source.get("GH_HOST") or "").strip().lower()
    if gh_host and gh_host != "github.com":
        return None, None
    gh_bin = shutil.which("gh", path=source.get("PATH"))
    if not gh_bin:
        return None, None
    clean_env = dict(source)
    clean_env["GH_PROMPT_DISABLED"] = "1"
    clean_env["GH_PAGER"] = ""
    clean_env["GH_DEBUG"] = "0"
    return gh_bin, clean_env


def _parse_http_status(stdout: str) -> int | None:
    for line in (stdout or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = _HTTP_STATUS_RE.match(stripped)
        return int(match.group(1)) if match else None
    return None


def _split_http_body(stdout: str) -> str:
    normalized = (stdout or "").replace("\r\n", "\n").replace("\r", "\n")
    if "\n\n" in normalized:
        return normalized.split("\n\n", 1)[1]
    return ""


def _resolve_gh_login(gh_bin: str, gh_env: dict[str, str], *, timeout: float = 1.5) -> str | None:
    try:
        res = subproc.run_with_timeout(
            [gh_bin, "api", "--hostname", "github.com", "--include", "/user"],
            timeout=timeout,
            env=gh_env,
            input_text="",
            cleanup_grace=0.5,
            capture_limit_bytes=65536,
        )
    except (subproc.SubprocTimeout, OSError):
        return None
    if res.returncode != 0 or _parse_http_status(res.stdout) != 200:
        return None
    try:
        payload = json.loads(_split_http_body(res.stdout))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    login = payload.get("login")
    if isinstance(login, str) and _GITHUB_LOGIN_RE.fullmatch(login):
        return login
    return None


def _resolve_gh_user_token(
    gh_bin: str,
    gh_env: dict[str, str],
    login: str,
    *,
    timeout: float = 1.5,
) -> str | None:
    """Resolve the stored gh token bound to ``login`` in memory only (never printed).

    Uses pipe-based capture (``capture_limit_bytes=None``) so ``subproc.run_with_timeout``
    never writes the token to a disk-backed ``tempfile.TemporaryFile``.
    """
    try:
        res = subproc.run_with_timeout(
            [gh_bin, "auth", "token", "--hostname", "github.com", "--user", login],
            timeout=timeout,
            env=gh_env,
            input_text="",
            cleanup_grace=0.5,
            capture_limit_bytes=None,
        )
    except (subproc.SubprocTimeout, OSError):
        return None
    if res.returncode != 0:
        return None
    token = (res.stdout or "").strip()
    if not token or len(token) > 4096 or "\n" in token or "\r" in token:
        return None
    return token


def _probe_github_star_status(
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    """Read-only check whether the signed-in gh user already starred the repo.

    Returns ("starred", None), ("gh_ready", login), or ("link_only", None).
    """
    gh_bin, gh_env = _gh_env_for_star_check(environ)
    if not gh_bin or gh_env is None:
        return "link_only", None
    try:
        res = subproc.run_with_timeout(
            [
                gh_bin,
                "api",
                "--hostname",
                "github.com",
                "--include",
                f"/user/starred/{STAR_PROMPT_REPO}",
            ],
            timeout=2.0,
            env=gh_env,
            input_text="",
            cleanup_grace=0.5,
            capture_limit_bytes=16384,
        )
    except (subproc.SubprocTimeout, OSError):
        return "link_only", None

    status = _parse_http_status(res.stdout)
    if res.returncode == 0 and status == 204:
        return "starred", None
    if status == 404:
        login = _resolve_gh_login(gh_bin, gh_env)
        if login:
            return "gh_ready", login
    return "link_only", None


def evaluate_star_prompt(
    args: object,
    config: dict | None,
    *,
    exit_code: int,
    active_sources_count: int,
    total_items: int,
    config_dir: Path | None = None,
    today: date | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Update local run count and return a one-time STAR_OFFER stderr marker or None.

    Checks terminal state (dismissed or damaged) before creating or acquiring
    any lock file, then rechecks under a bounded cross-process lock and claims
    dismissal before probing GitHub so concurrent runs never double-prompt and
    lock contention never stalls completed research.
    """
    if exit_code != 0:
        return None
    if (
        active_sources_count < STAR_PROMPT_MIN_ACTIVE_SOURCES
        or total_items < STAR_PROMPT_MIN_ITEMS
    ):
        return None
    target_dir = env.CONFIG_DIR if config_dir is None else config_dir
    if not is_star_prompt_eligible(args, config, config_dir=target_dir, environ=environ):
        return None
    assert target_dir is not None
    state_path = _star_prompt_state_path(target_dir)
    if state_path is None:
        return None

    # Fast terminal check before creating or locking .star-prompt.lock.
    pre_state, pre_ok = _read_star_prompt_state(state_path)
    if not pre_ok or (pre_state is not None and pre_state.get("dismissed")):
        return None

    today_str = (today or date.today()).isoformat()
    claimed_offer = False
    try:
        with _star_prompt_lock(target_dir):
            state, ok = _read_star_prompt_state(state_path)
            if not ok:
                return None
            if state is not None and state.get("dismissed"):
                return None
            runs = (state["runs"] if state else 0) + 1
            first_run_date = (
                state["first_run_date"]
                if state and state.get("first_run_date")
                else today_str
            )
            eligible = runs >= STAR_PROMPT_MIN_RUNS and today_str > first_run_date
            updated = {
                "version": STAR_PROMPT_SCHEMA_VERSION,
                "runs": runs,
                "first_run_date": first_run_date,
                "dismissed": bool(eligible),
            }
            if not _write_star_prompt_state(state_path, updated):
                return None
            claimed_offer = eligible
    except OSError:
        return None

    if not claimed_offer:
        return None

    mode, login = _probe_github_star_status(environ)
    if mode == "starred":
        return None
    if mode == "gh_ready" and login:
        return f"[last30days] STAR_OFFER: gh_ready:{login}"
    return "[last30days] STAR_OFFER: link_only"


def dismiss_star_prompt(*, config_dir: Path | None = None) -> tuple[bool, str]:
    """Persist permanent dismissal of the one-time star prompt."""
    target_dir = env.CONFIG_DIR if config_dir is None else config_dir
    if target_dir is None:
        return False, "Cannot dismiss star prompt: LAST30DAYS_CONFIG_DIR is disabled."
    state_path = _star_prompt_state_path(target_dir)
    assert state_path is not None
    pre_state, pre_ok = _read_star_prompt_state(state_path)
    if not pre_ok:
        return False, f"Cannot update star prompt state safely: {state_path}"
    if pre_state is not None and pre_state.get("dismissed"):
        return True, f"Star prompt already dismissed ({state_path})."
    try:
        with _star_prompt_lock(target_dir):
            state, ok = _read_star_prompt_state(state_path)
            if not ok:
                return False, f"Cannot update star prompt state safely: {state_path}"
            updated = {
                "version": STAR_PROMPT_SCHEMA_VERSION,
                "runs": state["runs"] if state else 0,
                "first_run_date": state["first_run_date"] if state else None,
                "dismissed": True,
            }
            if not _write_star_prompt_state(state_path, updated):
                return False, f"Failed to write star prompt dismissal: {state_path}"
    except OSError as exc:
        return False, f"Failed to dismiss star prompt: {exc}"
    return True, f"Star prompt dismissed ({state_path})."


def star_repo_via_gh(
    *,
    expected_login: str | None = None,
    config_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[int, str]:
    """Star mvanhorn/last30days-skill via authenticated gh after explicit user consent.

    Verifies the active github.com account BEFORE mutating local state and binds
    the PUT strictly to that verified login's stored gh token in child env only
    so an external account switch cannot star from a different account.
    """
    if expected_login is not None and not _GITHUB_LOGIN_RE.fullmatch(expected_login):
        return 2, "Invalid --expected-login value."

    gh_bin, gh_env = _gh_env_for_star_check(environ)
    if not gh_bin or gh_env is None:
        return 1, f"No personal github.com gh login available. Star manually at {STAR_PROMPT_URL}"

    login = _resolve_gh_login(gh_bin, gh_env, timeout=2.0)
    if not login:
        return 1, f"Could not verify active github.com gh account. Star manually at {STAR_PROMPT_URL}"
    if expected_login is not None and login.lower() != expected_login.lower():
        return (
            1,
            f"Active gh account (@{login}) does not match confirmed account (@{expected_login}). "
            f"Star manually at {STAR_PROMPT_URL}",
        )

    # Bind the PUT request strictly to the verified account token in memory only.
    bound_token = _resolve_gh_user_token(gh_bin, gh_env, login, timeout=2.0)
    if not bound_token:
        return (
            1,
            f"Could not bind GitHub token for @{login}. Star manually at {STAR_PROMPT_URL}",
        )
    put_env = dict(gh_env)
    put_env["GH_TOKEN"] = bound_token

    try:
        res = subproc.run_with_timeout(
            [
                gh_bin,
                "api",
                "--hostname",
                "github.com",
                "--include",
                "-X",
                "PUT",
                f"/user/starred/{STAR_PROMPT_REPO}",
                "--header",
                "Content-Length: 0",
            ],
            timeout=4.0,
            env=put_env,
            input_text="",
            cleanup_grace=0.5,
            capture_limit_bytes=16384,
        )
    except (subproc.SubprocTimeout, OSError):
        return 1, f"GitHub star request timed out or failed (not retried). Star manually at {STAR_PROMPT_URL}"

    target_dir = env.CONFIG_DIR if config_dir is None else config_dir
    if res.returncode == 0 and _parse_http_status(res.stdout) == 204:
        dismiss_note = ""
        if target_dir is not None:
            ok, err_msg = dismiss_star_prompt(config_dir=target_dir)
            if not ok:
                dismiss_note = f" (warning: could not save local dismissal: {err_msg})"
        return 0, f"Starred {STAR_PROMPT_REPO} on GitHub as @{login}.{dismiss_note}"

    if target_dir is not None:
        dismiss_star_prompt(config_dir=target_dir)
    return 1, f"Could not star {STAR_PROMPT_REPO} via gh. Star manually at {STAR_PROMPT_URL}"
