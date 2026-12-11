"""Search-first YouTube podcast discovery and timestamped VTT extraction.

Layers podcast- and interview-phrased YouTube queries with YouTube's native
long-duration search filters on top of ``youtube_yt``'s yt-dlp, SSRF, and
deadline primitives. Zero new API keys and zero new dependencies.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as _dt
import html as _html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from . import cjk, log, subproc, youtube_yt
from .relevance import token_overlap_relevance

# YouTube protobuf `sp` search filters combining Video + Long (>20m) + Upload Date.
# field 2 (0x12) SearchFilters:
#   field 1 (0x08): upload_date (3=week, 4=month, 5=year)
#   field 2 (0x10): type (1=video)
#   field 3 (0x18): duration (2=long >20m)
SP_WEEK_LONG = "EgYIAxABGAI="
SP_MONTH_LONG = "EgYIBBABGAI="
SP_YEAR_LONG = "EgYIBRABGAI="
SP_ANY_LONG = "EgQQARgC"

_LONG_UPLOAD_DATE_FILTERS: Tuple[Tuple[int, str], ...] = (
    (7, SP_WEEK_LONG),
    (31, SP_MONTH_LONG),
    (366, SP_YEAR_LONG),
)
_UPLOAD_FILTER_MAX_END_LAG_DAYS = 2

# Minimum duration tolerance (19 minutes) for YouTube's >20m server-side rounding.
MIN_DURATION_SECONDS = 1140
# Chapterless streams longer than 5 hours are usually ambient/24-7 loops.
MAX_CHAPTERLESS_DURATION_SECONDS = 18000
MAX_TIMESTAMP_FALLBACK_SECONDS = 28800

SEARCH_PLAYLIST_LIMITS: Dict[str, int] = {
    "quick": 4,
    "default": 8,
    "deep": 10,
}
VTT_FETCH_LIMITS: Dict[str, int] = {
    "quick": 2,
    "default": 4,
    "deep": 6,
}
MAX_PODCAST_CHANNELS = 3
CHANNEL_FLAT_PLAYLIST_END = 5
CHANNEL_HYDRATE_LIMIT = 2
MAX_HIGHLIGHTS_PER_EPISODE = 3
HIGHLIGHT_MAX_CHARS = 240
MIN_CLUSTERED_VTT_MENTIONS = 2
VTT_MENTION_CLUSTER_WINDOW_SECONDS = 120

# Module-level cap on concurrent direct HTTPS VTT fetches (runs outside _ytdlp_slots
# so VTT fetches never block yt-dlp, while keeping bounded_get subprocesses bounded).
_VTT_FETCH_SLOTS = threading.Semaphore(4)
_VTT_HTTP_TIMEOUT = 15.0
_SSH_VTT_HTTP_TIMEOUT = 8.0

# Per-run local direct-VTT HTTP 429 fast-fail flag (ContextVar, never a global bool).
class _VttFastFail:
    def __init__(self) -> None:
        self.tripped = False
        self._lock = threading.Lock()

    def trip(self) -> None:
        with self._lock:
            self.tripped = True


_vtt_fast_fail: contextvars.ContextVar[Optional[_VttFastFail]] = contextvars.ContextVar(
    "podcasts_vtt_fast_fail", default=None,
)

# In-run search cache (reset alongside youtube_yt.reset_search_cache()).
_search_cache: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
_search_cache_lock = threading.Lock()

# Strict channel validation: YouTube @handle (must include >=1 alphanumeric) or UC... channel ID only.
_CHANNEL_HANDLE_RE = re.compile(r"^@(?=[A-Za-z0-9._-]*[A-Za-z0-9])[A-Za-z0-9._-]{1,100}$")
_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")

# Brand-media divisions that emit >20m artist/music interviews and pollute company queries.
# Matched by exact normalized channel name (plus <Artist>VEVO suffix) or known channel ID;
# overridden when the user's topic explicitly names that division or host.
_BRAND_MEDIA_CHANNEL_NAMES = frozenset({
    "apple music",
    "beats 1",
    "vevo",
    "spotify",
    "amazon music",
    "youtube music",
})
_BRAND_MEDIA_CHANNEL_IDS = frozenset({
    "UC-9-kyTW8ZkZNDHQJ6FgpwQ",  # YouTube Music topic
})

_BRAND_MEDIA_OVERRIDE_HINTS: Dict[str, Tuple[str, ...]] = {
    "apple music": ("apple music", "zane lowe", "beats 1"),
    "beats 1": ("beats 1", "apple music", "zane lowe"),
    "vevo": ("vevo",),
    "spotify": ("spotify",),
    "amazon music": ("amazon music",),
    "youtube music": ("youtube music",),
}

# Sponsor-read markers; cues within [-30s, +90s] of a marker are excluded from
# transcript mention scoring and highlight extraction.
_SPONSOR_WINDOW_BEFORE = 30
_SPONSOR_WINDOW_AFTER = 90
_SPONSOR_RE = re.compile(
    r"\b(?:sponsored by|brought to you by|this episode is brought to you|"
    r"promo code|use code|discount code|coupon code|percent off|% off|"
    r"check out our sponsor|today'?s sponsor|our sponsor today|"
    r"special offer for our listeners|go to [a-z0-9-]+\.(?:com|io|co)/)\b",
    re.IGNORECASE,
)
_SPONSOR_CHAPTER_RE = re.compile(
    r"\b(?:sponsors?|ad\s*reads?|ad\s*breaks?|promo\s*code|partner\s+message)\b"
    r"|^\s*(?:ads|ad\s*spot|promo)\s*$",
    re.IGNORECASE,
)

# Stopwords excluded when deriving entity/topic tokens for podcast mention matching.
_TOPIC_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "for", "of", "to", "in", "on", "at", "by",
    "with", "from", "about", "what", "how", "why", "who", "when", "where",
    "is", "are", "was", "were", "be", "vs", "versus", "new", "latest", "best",
    "top", "news", "review", "podcast", "podcasts", "interview", "interviews",
    "episode", "full", "show", "inc", "corp", "llc", "ltd", "co",
})

_VTT_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
)
_VTT_TAG_RE = re.compile(r"<[^>]+>")


def _log(msg: str) -> None:
    log.source_log("Podcasts", msg, tty_only=False)


def reset_search_cache() -> None:
    """Clear the in-run podcast search cache."""
    with _search_cache_lock:
        _search_cache.clear()


@contextlib.contextmanager
def vtt_fast_fail_scope() -> Iterator[_VttFastFail]:
    """Share one 429 fast-fail state across podcast fetches in a run."""
    existing = _vtt_fast_fail.get()
    if existing is not None:
        yield existing
        return
    state = _VttFastFail()
    token = _vtt_fast_fail.set(state)
    try:
        yield state
    finally:
        _vtt_fast_fail.reset(token)


_vtt_fast_fail_scope = vtt_fast_fail_scope


def validate_podcast_channel(raw: str) -> Optional[str]:
    """Normalize and validate one YouTube podcast channel handle or UC channel ID.

    Accepts ``@handle``, bare handle (normalized to ``@handle`` when safe), or
    ``UC...`` channel ID. Rejects URLs, whitespace, leading hyphens, and unsafe
    characters so values can never inject yt-dlp flags or arbitrary targets.
    """
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.startswith("-") or any(ch.isspace() for ch in cleaned):
        return None
    if "://" in cleaned or "/" in cleaned or "\\" in cleaned or "?" in cleaned or "#" in cleaned:
        return None
    if _CHANNEL_ID_RE.fullmatch(cleaned):
        return cleaned
    if _CHANNEL_HANDLE_RE.fullmatch(cleaned):
        return cleaned
    candidate = f"@{cleaned}"
    if _CHANNEL_HANDLE_RE.fullmatch(candidate):
        return candidate
    return None


def parse_podcast_channels(
    raw_channels: Optional[Sequence[str] | str],
    *,
    cap: int = MAX_PODCAST_CHANNELS,
) -> Tuple[List[str], List[str]]:
    """Parse, validate, deduplicate, and cap podcast channel specs.

    Returns ``(valid_channels, invalid_entries)``.
    """
    if not raw_channels:
        return [], []
    if isinstance(raw_channels, str):
        parts = [p.strip() for p in raw_channels.split(",") if p.strip()]
    else:
        parts = [str(p).strip() for p in raw_channels if str(p).strip()]

    valid: List[str] = []
    invalid: List[str] = []
    seen: set[str] = set()
    for entry in parts:
        norm = validate_podcast_channel(entry)
        if norm is None:
            invalid.append(entry)
            continue
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            valid.append(norm)
    return valid[:max(0, cap)], invalid


def _channel_videos_url(channel: str) -> str:
    if _CHANNEL_ID_RE.fullmatch(channel):
        return f"https://www.youtube.com/channel/{channel}/videos"
    if _CHANNEL_HANDLE_RE.fullmatch(channel):
        return f"https://www.youtube.com/{channel}/videos"
    raise ValueError(f"invalid podcast channel: {channel!r}")


def select_sp_filter(
    from_date: str,
    to_date: str,
    *,
    today: Optional[_dt.date] = None,
    evergreen: bool = False,
) -> str:
    """Choose the YouTube ``sp`` filter combining Video + Long (>20m) + date window.

    Relative upload-date filters count backward from ``today``, so historical
    ``--as-of`` windows whose end lags ``today`` by more than 2 days drop the
    tight relative date code (using Year+Long when the full span is within a
    year, otherwise Long-only ``EgQQARgC``).
    """
    if evergreen:
        return SP_ANY_LONG
    try:
        start = _dt.date.fromisoformat(from_date)
        end = _dt.date.fromisoformat(to_date)
    except ValueError:
        return SP_ANY_LONG
    ref_today = today or _dt.datetime.now(_dt.timezone.utc).date()
    end_lag = (ref_today - end).days
    if end_lag > _UPLOAD_FILTER_MAX_END_LAG_DAYS:
        return SP_ANY_LONG
    span = max(0, (ref_today - start).days)
    for max_days, sp in _LONG_UPLOAD_DATE_FILTERS:
        if span <= max_days:
            return sp
    return SP_ANY_LONG


def build_podcast_queries(
    topic: str,
    *,
    person_run: bool = False,
    person_employer: Optional[str] = None,
) -> List[str]:
    """Construct podcast- and interview-phrased YouTube search queries."""
    cleaned = re.sub(r"\s+", " ", (topic or "").strip()).strip("?!.")
    if not cleaned:
        return []
    # Strip trailing "podcast"/"interview" if the user already wrote it so we don't duplicate.
    core = youtube_yt._extract_core_subject(cleaned) or cleaned
    core_no_pod = re.sub(r"\b(?:podcasts?|interviews?)\b", "", core, flags=re.IGNORECASE)
    core_no_pod = re.sub(r"\s+", " ", core_no_pod).strip() or cleaned

    if person_run:
        quoted = f'"{core_no_pod}"' if " " in core_no_pod else core_no_pod
        queries: List[str] = []
        emp = (person_employer or "").strip()
        if emp:
            emp_q = f'"{emp}"' if " " in emp else emp
            queries.append(f"{quoted} {emp_q} podcast OR interview")
        queries.append(f"{quoted} podcast OR interview")
        return queries

    # Quote multi-word entities (up to 4 words) to preserve entity precision on YouTube.
    words = core_no_pod.split()
    if 2 <= len(words) <= 3:
        primary = f'"{core_no_pod}" podcast OR interview'
    else:
        primary = f"{core_no_pod} podcast OR interview"
    return [primary]


def _extract_topic_terms(topic: str) -> List[str]:
    """Return lowercase phrase + significant terms used for chapter/VTT matching."""
    cleaned = re.sub(r"[^\w\s-]", " ", (topic or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return []
    raw_tokens = [t for t in cleaned.split() if t and t not in _TOPIC_STOPWORDS and len(t) >= 2]
    terms: List[str] = []
    if len(raw_tokens) >= 2:
        terms.append(" ".join(raw_tokens))
    for tok in raw_tokens:
        if tok not in terms:
            terms.append(tok)
    return terms or [cleaned]


_PLATFORM_BOILERPLATE_PHRASES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("apple podcasts", re.compile(r"\bapple\s+podcasts?\b", re.IGNORECASE)),
    ("google podcasts", re.compile(r"\bgoogle\s+podcasts?\b", re.IGNORECASE)),
    ("youtube music", re.compile(r"\byoutube\s+music\b", re.IGNORECASE)),
    ("amazon music", re.compile(r"\bamazon\s+music\b", re.IGNORECASE)),
    ("spotify", re.compile(r"\b(?:listen|subscribe|follow|rate|find\s+us|available)\s+(?:to\s+us\s+)?on\s+spotify\b", re.IGNORECASE)),
)
_LISTEN_ON_BOILERPLATE_RE = re.compile(
    r"\b(?:listen|subscribe|follow|rate(?:\s+and\s+review)?|find\s+us|available)"
    r"\s+(?:to\s+us\s+|now\s+)?on\s+"
    r"(?:apple\s+podcasts?|spotify|google\s+podcasts?|amazon\s+music|youtube\s+music|pocket\s+casts|overcast)"
    r"(?:\s*(?:,|and|or|/|\|)\s*(?:apple\s+podcasts?|spotify|google\s+podcasts?|amazon\s+music|youtube\s+music|pocket\s+casts|overcast))*",
    re.IGNORECASE,
)


def _strip_platform_boilerplate(text: str, topic: str) -> str:
    """Remove podcast-directory promo boilerplate unless the topic itself names it."""
    if not text:
        return ""
    topic_low = (topic or "").lower()
    cleaned = _LISTEN_ON_BOILERPLATE_RE.sub(" ", text)
    for phrase, pat in _PLATFORM_BOILERPLATE_PHRASES:
        if phrase not in topic_low:
            cleaned = pat.sub(" ", cleaned)
    return cleaned


def _word_match(token: str, text_lower: str) -> bool:
    # Pure CJK topics occur inside unspaced sentences, not between \w boundaries.
    # Mixed tokens keep their Latin/digit boundaries (AI must not match OpenAI).
    if cjk.has_cjk(token) and all(
        not ch.isalnum() or cjk.has_cjk(ch) for ch in token
    ):
        return token in text_lower
    return re.search(rf"(?<!\w){re.escape(token)}(?!\w)", text_lower) is not None


def _text_matches_topic(text: str, topic: str, terms: Sequence[str]) -> bool:
    if not text or not terms:
        return False
    scrubbed = _strip_platform_boilerplate(text, topic)
    low = scrubbed.lower()
    if len(terms) > 1 and _word_match(terms[0], low):
        return True
    sig_tokens = [t for t in terms if " " not in t]
    if not sig_tokens:
        return _word_match(terms[0], low)
    if len(sig_tokens) == 1:
        return _word_match(sig_tokens[0], low)
    hits = sum(1 for tok in sig_tokens if _word_match(tok, low))
    if hits >= max(2, (len(sig_tokens) + 1) // 2):
        return True
    return token_overlap_relevance(topic, scrubbed) >= 0.45


def _is_brand_media_noise(channel_name: str, channel_id: str, topic: str) -> bool:
    """Drop brand-media music/interview divisions unless explicitly targeted by topic."""
    chan_low = re.sub(r"\s+", " ", (channel_name or "").strip().lower())
    topic_low = (topic or "").lower()

    if channel_id and channel_id in _BRAND_MEDIA_CHANNEL_IDS:
        if chan_low and chan_low in topic_low:
            return False
        return True

    if chan_low == "vevo" or chan_low.endswith("vevo"):
        if "vevo" in topic_low:
            return False
        return True

    if chan_low in _BRAND_MEDIA_CHANNEL_NAMES:
        overrides = _BRAND_MEDIA_OVERRIDE_HINTS.get(chan_low, (chan_low,))
        if any(hint in topic_low for hint in overrides):
            return False
        return True

    return False


def _format_timestamp(seconds: int) -> str:
    sec = max(0, int(seconds))
    hours, rem = divmod(sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def build_timestamp_url(video_id: str, start_seconds: float | int, duration: Optional[int] = None) -> str:
    """Build a strictly validated, clamped YouTube ``&t=<seconds>s`` jump URL."""
    base = youtube_yt._youtube_watch_url(video_id)
    cap = int(duration) if isinstance(duration, (int, float)) and duration > 0 else MAX_TIMESTAMP_FALLBACK_SECONDS
    clamped = max(0, min(int(start_seconds), cap))
    return f"{base}&t={clamped}s"


def select_vtt_caption_url(video_json: Dict[str, Any]) -> Optional[str]:
    """Select the best allowed HTTPS ``.vtt`` caption URL from ``yt-dlp --dump-json``.

    Prefers manual ``subtitles`` before ``automatic_captions`` and iterates languages
    in ``youtube_yt._ytdlp_request_langs()`` order (``-orig`` before plain lang to
    avoid YouTube auto-dub HTTP 429s).
    """
    lang_order = [
        lang.strip()
        for lang in youtube_yt._ytdlp_request_langs().split(",")
        if lang.strip()
    ]
    for container_key in ("subtitles", "automatic_captions"):
        tracks_map = video_json.get(container_key)
        if not isinstance(tracks_map, dict):
            continue
        # Try requested languages in exact priority order, then any en-* variant.
        candidate_langs: List[str] = list(lang_order)
        for key in tracks_map:
            if isinstance(key, str) and key.startswith("en") and key not in candidate_langs:
                candidate_langs.append(key)
        for lang in candidate_langs:
            tracks = tracks_map.get(lang)
            if not isinstance(tracks, list):
                continue
            for track in tracks:
                if not isinstance(track, dict):
                    continue
                if track.get("ext") != "vtt":
                    continue
                url = track.get("url")
                if isinstance(url, str) and youtube_yt._is_allowed_youtube_transcript_url(url):
                    return url
    return None


def _parse_vtt_seconds(hours: Optional[str], minutes: str, seconds: str, millis: str) -> float:
    h = int(hours) if hours else 0
    return h * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def parse_vtt_cues(vtt_text: str) -> List[Tuple[int, str]]:
    """Parse WebVTT into deduplicated ``(start_seconds, clean_text)`` cues."""
    if not vtt_text:
        return []
    cues: List[Tuple[int, str]] = []
    prev_text = ""
    prev_parts: List[str] = []
    prev_end = 0.0
    lines = vtt_text.replace("\r\n", "\n").split("\n")
    idx = 0
    n = len(lines)
    while idx < n:
        line = lines[idx].strip()
        match = _VTT_TIME_RE.search(line)
        if not match:
            idx += 1
            continue
        start_time = _parse_vtt_seconds(match.group(1), match.group(2), match.group(3), match.group(4))
        start_sec = int(start_time + 0.5)
        idx += 1
        cue_parts: List[str] = []
        while idx < n and lines[idx].strip() != "":
            raw_line = lines[idx].strip()
            if _VTT_TIME_RE.search(raw_line):
                break
            if raw_line.startswith(("NOTE", "STYLE", "REGION")):
                idx += 1
                continue
            cleaned = _html.unescape(_VTT_TAG_RE.sub("", raw_line))
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if cleaned and not re.fullmatch(r"\d+", cleaned):
                cue_parts.append(cleaned)
            idx += 1
        if not cue_parts:
            continue
        # Rolling captions can carry several trailing lines from the previous cue.
        overlap = min(len(prev_parts), len(cue_parts)) if start_time <= prev_end else 0
        while overlap and prev_parts[-overlap:] != cue_parts[:overlap]:
            overlap -= 1
        prev_parts = cue_parts
        prev_end = _parse_vtt_seconds(match.group(5), match.group(6), match.group(7), match.group(8))
        text = " ".join(cue_parts[overlap:]).strip()
        if not text:
            continue
        if prev_text and text == prev_text:
            continue
        if prev_text and prev_text.endswith(text):
            continue
        cues.append((start_sec, text))
        prev_text = text
    return cues


def _sponsor_intervals(cues: Sequence[Tuple[int, str]]) -> List[Tuple[int, int]]:
    """Identify ``[start - 30s, start + 90s]`` sponsor-read exclusion intervals."""
    intervals: List[Tuple[int, int]] = []
    for sec, text in cues:
        if _SPONSOR_RE.search(text):
            intervals.append((max(0, sec - _SPONSOR_WINDOW_BEFORE), sec + _SPONSOR_WINDOW_AFTER))
    if not intervals:
        return []
    intervals.sort()
    merged: List[Tuple[int, int]] = [intervals[0]]
    for s, e in intervals[1:]:
        if s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _in_intervals(sec: int, intervals: Sequence[Tuple[int, int]]) -> bool:
    for s, e in intervals:
        if s <= sec <= e:
            return True
        if sec < s:
            return False
    return False


def _clean_quote(text: str, max_chars: int = HIGHLIGHT_MAX_CHARS) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    cleaned = re.sub(r"https?://\S+", "", cleaned).strip()
    cleaned = cleaned.replace('"', "'")
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars]
    last_punct = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if last_punct >= max_chars // 2:
        return cut[: last_punct + 1].strip()
    last_space = cut.rfind(" ")
    if last_space > 0:
        return cut[:last_space].rstrip(",;:") + "..."
    return cut


def _collect_excerpt_around(
    cues: Sequence[Tuple[int, str]],
    center_index: int,
    *,
    start_sec: Optional[int] = None,
    end_sec: Optional[int] = None,
    sponsor_spans: Sequence[Tuple[int, int]] = (),
) -> Tuple[int, str]:
    """Assemble a clean 1-2 sentence quote around ``center_index`` or within a chapter span."""
    if not cues:
        return 0, ""
    if start_sec is not None:
        window_end = end_sec if end_sec is not None else start_sec + 75
        span_cues = [
            (s, t)
            for s, t in cues
            if start_sec <= s <= min(window_end, start_sec + 90)
            and not _in_intervals(s, sponsor_spans)
        ]
        if span_cues:
            joined = " ".join(t for _, t in span_cues[:8])
            return span_cues[0][0], _clean_quote(joined)
        # Never fall through to opening captions when a chapter span has no usable cues.
        return start_sec, ""
    # Back up ~5-10 seconds to catch the start of the sentence without crossing sponsor windows.
    target_sec = cues[center_index][0]
    lo = center_index
    while (
        lo > 0
        and target_sec - cues[lo - 1][0] <= 10
        and (center_index - lo) < 3
        and not _in_intervals(cues[lo - 1][0], sponsor_spans)
    ):
        lo -= 1
    hi = min(len(cues), center_index + 6)
    chosen = [(s, t) for s, t in cues[lo:hi] if not _in_intervals(s, sponsor_spans)]
    if not chosen:
        return target_sec, ""
    joined = " ".join(t for _, t in chosen)
    return chosen[0][0], _clean_quote(joined)


def _find_clustered_vtt_mentions(
    cues: Sequence[Tuple[int, str]],
    topic: str,
    terms: Sequence[str],
    sponsor_spans: Sequence[Tuple[int, int]],
) -> List[Tuple[int, int]]:
    """Return ``(cue_index, start_sec)`` for non-sponsor cues matching ``topic``."""
    hits: List[Tuple[int, int]] = []
    for idx, (sec, text) in enumerate(cues):
        if _in_intervals(sec, sponsor_spans):
            continue
        if _text_matches_topic(text, topic, terms):
            hits.append((idx, sec))
    return hits


def _best_mention_clusters(
    hits: Sequence[Tuple[int, int]],
    *,
    window_seconds: int = VTT_MENTION_CLUSTER_WINDOW_SECONDS,
) -> List[Tuple[int, int, int]]:
    """Group mention hits into 120s clusters; returns ``(cluster_count, first_idx, first_sec)``."""
    if not hits:
        return []
    clusters: List[Tuple[int, int, int]] = []
    used_until = -1
    for i, (cue_idx, sec) in enumerate(hits):
        if sec <= used_until:
            continue
        # Count hits in [sec, sec + window_seconds].
        count = 0
        last_sec = sec
        for j in range(i, len(hits)):
            if hits[j][1] - sec <= window_seconds:
                count += 1
                last_sec = hits[j][1]
            else:
                break
        clusters.append((count, cue_idx, sec))
        used_until = last_sec
    clusters.sort(key=lambda c: (-c[0], c[2]))
    return clusters


def extract_podcast_highlights(
    *,
    video_id: str,
    title: str,
    description: str,
    duration: Optional[int],
    chapters: Sequence[Dict[str, Any]],
    cues: Sequence[Tuple[int, str]],
    topic: str,
    channel_name: str = "",
) -> Tuple[List[Dict[str, Any]], bool, int]:
    """Extract chapter-first or clustered-VTT timestamped highlights.

    Returns ``(timestamped_highlights, passes_relevance_bar, best_cluster_mentions)``.
    """
    terms = _extract_topic_terms(topic)
    sponsor_spans = _sponsor_intervals(cues)

    # 1. Check chapters for topic matches (excluding sponsor-read chapters/windows).
    matched_chapters: List[Dict[str, Any]] = []
    topic_allows_sponsor = bool(_SPONSOR_CHAPTER_RE.search(topic or ""))
    for ch in chapters:
        ch_title = str(ch.get("title") or "").strip()
        if not ch_title:
            continue
        if not topic_allows_sponsor and (
            _SPONSOR_RE.search(ch_title) or _SPONSOR_CHAPTER_RE.search(ch_title)
        ):
            continue
        if not _text_matches_topic(ch_title, topic, terms):
            continue
        ch_start = int(ch.get("start_seconds") or 0)
        raw_end = ch.get("end_seconds")
        ch_end = int(raw_end) if isinstance(raw_end, (int, float)) else ch_start + 90
        if cues and sponsor_spans:
            ch_cues = [(s, t) for s, t in cues if ch_start <= s <= min(ch_end, ch_start + 90)]
            if ch_cues and all(_in_intervals(s, sponsor_spans) for s, _ in ch_cues):
                continue
            if not ch_cues and _in_intervals(ch_start, sponsor_spans):
                continue
        matched_chapters.append(ch)

    # 2. Check VTT cues for non-sponsor topic mentions.
    vtt_hits = _find_clustered_vtt_mentions(cues, topic, terms, sponsor_spans)
    clusters = _best_mention_clusters(vtt_hits)
    best_cluster_mentions = clusters[0][0] if clusters else 0

    # 3. Title match (relevance bar: title, chapter, or >=2 clustered non-sponsor VTT mentions).
    title_matches = _text_matches_topic(title, topic, terms)

    passes_bar = (
        title_matches
        or bool(matched_chapters)
        or best_cluster_mentions >= MIN_CLUSTERED_VTT_MENTIONS
    )
    if not passes_bar:
        return [], False, best_cluster_mentions

    highlights: List[Dict[str, Any]] = []
    seen_buckets: set[int] = set()

    # Prefer matching chapters first (anchor at chapter.start_seconds).
    for ch in matched_chapters:
        if len(highlights) >= MAX_HIGHLIGHTS_PER_EPISODE:
            break
        raw_start = int(ch.get("start_seconds") or 0)
        raw_end = ch.get("end_seconds")
        cap = int(duration) if duration and duration > 0 else MAX_TIMESTAMP_FALLBACK_SECONDS
        start_sec = max(0, min(raw_start, cap))
        bucket = start_sec // 60
        if bucket in seen_buckets:
            continue
        seen_buckets.add(bucket)
        ch_title = str(ch.get("title") or "").strip()
        quote_text = ""
        chapter_only = False
        if cues:
            _, quote_text = _collect_excerpt_around(
                cues,
                0,
                start_sec=start_sec,
                end_sec=int(raw_end) if isinstance(raw_end, (int, float)) else None,
                sponsor_spans=sponsor_spans,
            )
        if not quote_text:
            quote_text = _clean_quote(ch_title)
            chapter_only = True
        hl_entry: Dict[str, Any] = {
            "text": quote_text,
            "start_seconds": start_sec,
            "timestamp": _format_timestamp(start_sec),
            "chapter": ch_title,
            "url": build_timestamp_url(video_id, start_sec, duration),
        }
        if chapter_only:
            hl_entry["chapter_only"] = True
        highlights.append(hl_entry)

    # Fill remaining slots from clustered non-sponsor VTT mentions.
    for _, cue_idx, _ in clusters:
        if len(highlights) >= MAX_HIGHLIGHTS_PER_EPISODE:
            break
        start_sec, quote_text = _collect_excerpt_around(
            cues, cue_idx, sponsor_spans=sponsor_spans
        )
        if not quote_text:
            continue
        cap = int(duration) if duration and duration > 0 else MAX_TIMESTAMP_FALLBACK_SECONDS
        start_sec = max(0, min(start_sec, cap))
        bucket = start_sec // 60
        if bucket in seen_buckets:
            continue
        seen_buckets.add(bucket)
        # Find enclosing chapter title if chapters exist.
        enclosing_ch = ""
        for ch in chapters:
            cs = int(ch.get("start_seconds") or 0)
            ce = ch.get("end_seconds")
            if cs <= start_sec and (ce is None or start_sec < int(ce)):
                enclosing_ch = str(ch.get("title") or "").strip()
        highlights.append({
            "text": quote_text,
            "start_seconds": start_sec,
            "timestamp": _format_timestamp(start_sec),
            "chapter": enclosing_ch,
            "url": build_timestamp_url(video_id, start_sec, duration),
        })

    return highlights, True, best_cluster_mentions


def _fetch_vtt_direct(vtt_url: str, *, timeout: float) -> Tuple[Optional[str], Optional[int]]:
    """Fetch one validated ``.vtt`` caption URL via ``youtube_yt._read_transcript_url``.

    Returns ``(vtt_text, http_status_code_on_error)``.
    """
    ff = _vtt_fast_fail.get()
    if ff is not None and ff.tripped:
        return None, 429
    if not youtube_yt._is_allowed_youtube_transcript_url(vtt_url):
        _log(f"Refused disallowed podcast VTT URL: {vtt_url!r}")
        return None, None
    req = urllib.request.Request(
        vtt_url,
        headers={
            "User-Agent": youtube_yt._YT_USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        text = youtube_yt._read_transcript_url(req, timeout)
        return text, None
    except urllib.error.HTTPError as exc:
        code = getattr(exc, "code", None)
        if code == 429 and ff is not None:
            ff.trip()
            _log("Podcast VTT fetch hit HTTP 429; fast-failing remaining local VTT fetches for this run")
        elif code == 403:
            _log("Podcast VTT fetch hit HTTP 403 for one video; skipping captions for this episode")
        else:
            _log(f"Podcast VTT HTTP error ({code}): {exc}")
        return None, code
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        if "429" in str(exc) and ff is not None:
            ff.trip()
            _log("Podcast VTT fetch hit 429; fast-failing remaining local VTT fetches for this run")
        else:
            _log(f"Podcast VTT fetch failed: {exc}")
        return None, None


def _fetch_vtts_parallel(
    candidates: Sequence[Dict[str, Any]],
    *,
    vtt_limit: int,
) -> Tuple[Dict[str, str], int, int]:
    """Fetch up to ``vtt_limit`` direct ``.vtt`` transcripts outside ``_ytdlp_slots``.

    Uses daemon threads launched with ``contextvars.copy_context().run`` so
    ``youtube_yt._lane_deadline()``, ``_ssh_host_override``, cancel events, and
    the per-run 429 fast-fail flag propagate cleanly, bounded by module-level
    ``_VTT_FETCH_SLOTS = Semaphore(4)``.

    Returns ``(vtt_by_video_id, attempted_count, failed_count)``.
    """
    targets: List[Tuple[str, str]] = []
    for cand in candidates:
        if len(targets) >= vtt_limit:
            break
        vid = cand.get("video_id", "")
        vtt_url = cand.get("_vtt_url")
        if vid and vtt_url:
            targets.append((vid, vtt_url))
    if not targets:
        return {}, 0, 0

    ssh_active = bool(youtube_yt._ytdlp_ssh_host())
    per_req_timeout = _SSH_VTT_HTTP_TIMEOUT if ssh_active else _VTT_HTTP_TIMEOUT

    results: Dict[str, str] = {}
    failures: List[str] = []
    lock = threading.Lock()
    threads: List[threading.Thread] = []

    def _worker(vid: str, url: str) -> None:
        # Write-free read-only HTTP fetch; safe to abandon on lane deadline.
        deadline = youtube_yt._lane_deadline()
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                with lock:
                    failures.append(vid)
                return
            acquired = _VTT_FETCH_SLOTS.acquire(timeout=rem)
        else:
            acquired = _VTT_FETCH_SLOTS.acquire(timeout=per_req_timeout * 2)
        if not acquired:
            with lock:
                failures.append(vid)
            return
        try:
            eff_timeout = per_req_timeout
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    with lock:
                        failures.append(vid)
                    return
                eff_timeout = min(per_req_timeout, rem)
            text, err_code = _fetch_vtt_direct(url, timeout=eff_timeout)
            with lock:
                if text:
                    results[vid] = text
                else:
                    failures.append(vid)
        except Exception as exc:
            _log(f"Unexpected podcast VTT worker error for {vid}: {exc}")
            with lock:
                failures.append(vid)
        finally:
            _VTT_FETCH_SLOTS.release()

    for vid, url in targets:
        ctx = contextvars.copy_context()
        t = threading.Thread(target=ctx.run, args=(_worker, vid, url), daemon=True)
        t.start()
        threads.append(t)

    # Join up to the lane deadline (or bounded cap) so we never hang past budget.
    lane_deadline = youtube_yt._lane_deadline()
    join_until = lane_deadline if lane_deadline is not None else (time.monotonic() + per_req_timeout + 5.0)
    for t in threads:
        rem = max(0.0, join_until - time.monotonic())
        t.join(timeout=rem)

    with lock:
        done_ids = set(results) | set(failures)
        abandoned = sum(1 for vid, _ in targets if vid not in done_ids)
        failed_total = len(failures) + abandoned
        out_results = dict(results)

    return out_results, len(targets), failed_total


def _parse_video_json(video: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Parse one ``yt-dlp --dump-json`` video dict into an internal podcast candidate."""
    video_id = video.get("id", "")
    if not youtube_yt._is_valid_video_id(video_id):
        return None
    live_status = str(video.get("live_status") or "").lower()
    if live_status in ("is_live", "is_upcoming"):
        return None

    duration_raw = video.get("duration")
    duration = int(duration_raw) if isinstance(duration_raw, (int, float)) and duration_raw > 0 else 0

    raw_chapters = video.get("chapters")
    chapters: List[Dict[str, Any]] = []
    if isinstance(raw_chapters, list):
        for ch in raw_chapters:
            if not isinstance(ch, dict):
                continue
            ch_title = str(ch.get("title") or "").strip()
            st = ch.get("start_time")
            et = ch.get("end_time")
            if ch_title and isinstance(st, (int, float)) and st >= 0:
                start_s = int(st)
                chapters.append({
                    "title": ch_title,
                    "start_seconds": start_s,
                    "end_seconds": int(et) if isinstance(et, (int, float)) and et >= st else None,
                    "url": build_timestamp_url(video_id, start_s, duration or None),
                })

    # Duration gates: >= 19m (1140s), and reject >5h chapterless ambient loops.
    if duration < MIN_DURATION_SECONDS:
        return None
    if duration > MAX_CHAPTERLESS_DURATION_SECONDS and not chapters:
        return None

    upload_date = str(video.get("upload_date") or "")
    date_str: Optional[str] = None
    if len(upload_date) == 8 and upload_date.isdigit():
        date_str = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"

    channel_name = str(video.get("channel") or video.get("uploader") or "").strip()
    channel_id = str(video.get("channel_id") or "").strip()
    title = str(video.get("title") or "").strip()
    description = str(video.get("description") or "")[:1500]
    views = int(video.get("view_count") or 0)
    likes = int(video.get("like_count") or 0)
    comments = int(video.get("comment_count") or 0)

    return {
        "video_id": video_id,
        "title": title,
        "url": youtube_yt._youtube_watch_url(video_id),
        "channel_name": channel_name,
        "channel_id": channel_id,
        "date": date_str,
        "duration": duration,
        "chapters": chapters,
        "description": description,
        "engagement": {
            "views": views,
            "likes": likes,
            "comments": comments,
        },
        "_vtt_url": select_vtt_caption_url(video),
    }


def _run_results_search(
    query: str,
    *,
    sp: str,
    count: int,
    timeout: float,
) -> Tuple[List[Dict[str, Any]], Optional[str], bool]:
    """Run one ``yt-dlp --dump-json`` YouTube results search under ``_ytdlp_slots``.

    Returns ``(parsed_candidates, error_string, blocked)``.
    """
    qs = urllib.parse.urlencode({"search_query": query, "sp": sp})
    url = f"https://www.youtube.com/results?{qs}"
    cmd = [
        "yt-dlp",
        "--ignore-config",
        "--no-cookies-from-browser",
        "--ignore-errors",
        "--ignore-no-formats-error",
        "--playlist-end",
        str(count),
        "--dump-json",
        "--no-warnings",
        "--no-download",
        "--",
        url,
    ]
    wrapped = youtube_yt.wrap_ytdlp_cmd(cmd)
    try:
        result = youtube_yt._run_ytdlp(wrapped, timeout=timeout, abort_if_blocked=True)
    except youtube_yt._YtdlpBlocked:
        return [], "YouTube bot-check/rate-limit active for podcasts", True
    except subproc.SubprocTimeout as exc:
        _log(f"Podcast yt-dlp search timed out: {exc}")
        return [], f"Podcast search timed out: {exc}", False
    except FileNotFoundError:
        return [], "yt-dlp not found", False

    stderr = result.stderr or ""
    blocked = result.returncode != 0 and youtube_yt._is_youtube_bot_or_rate_limit(stderr)
    err_str: Optional[str] = None
    if result.returncode != 0 and not (result.stdout or "").strip():
        first_line = youtube_yt._first_stderr_line(stderr)
        err_str = f"yt-dlp podcast search failed: {first_line}"
        _log(err_str)

    parsed: List[Dict[str, Any]] = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(raw, dict):
            item = _parse_video_json(raw)
            if item is not None:
                parsed.append(item)

    return parsed, err_str, blocked


def _inspect_channels_two_stage(
    channels: Sequence[str],
    *,
    topic: str,
    from_date: str,
    to_date: str,
    timeout: float,
) -> List[Dict[str, Any]]:
    """Two-stage bounded channel lookup: ``--flat-playlist`` screen -> selective ``--dump-json``."""
    terms = _extract_topic_terms(topic)
    hydrated: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    for channel in channels:
        if youtube_yt._youtube_transcripts_blocked() or youtube_yt._lane_out_of_time():
            break
        try:
            chan_url = _channel_videos_url(channel)
        except ValueError:
            continue
        flat_cmd = [
            "yt-dlp",
            "--ignore-config",
            "--no-cookies-from-browser",
            "--ignore-errors",
            "--ignore-no-formats-error",
            "--flat-playlist",
            "--playlist-end",
            str(CHANNEL_FLAT_PLAYLIST_END),
            "--dump-json",
            "--no-warnings",
            "--no-download",
            "--",
            chan_url,
        ]
        try:
            flat_res = youtube_yt._run_ytdlp(
                youtube_yt.wrap_ytdlp_cmd(flat_cmd),
                timeout=min(timeout, 30.0),
                abort_if_blocked=True,
            )
        except (youtube_yt._YtdlpBlocked, subproc.SubprocTimeout, FileNotFoundError):
            break

        # Screen flat entries by duration (>=19m) and title/description relevance.
        pick_ids: List[str] = []
        for line in (flat_res.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            vid = entry.get("id", "")
            if not youtube_yt._is_valid_video_id(vid) or vid in seen_ids:
                continue
            dur = entry.get("duration")
            if isinstance(dur, (int, float)) and 0 < dur < MIN_DURATION_SECONDS:
                continue
            title = str(entry.get("title") or "")
            desc = str(entry.get("description") or "")
            if _text_matches_topic(f"{title} {desc}", topic, terms):
                pick_ids.append(vid)
                seen_ids.add(vid)
            if len(pick_ids) >= CHANNEL_HYDRATE_LIMIT:
                break

        # Stage 2: hydrate only screened video URLs.
        for vid in pick_ids:
            if youtube_yt._youtube_transcripts_blocked() or youtube_yt._lane_out_of_time():
                break
            watch_url = youtube_yt._youtube_watch_url(vid)
            meta_cmd = [
                "yt-dlp",
                "--ignore-config",
                "--no-cookies-from-browser",
                "--ignore-errors",
                "--ignore-no-formats-error",
                "--dump-json",
                "--no-warnings",
                "--no-download",
                "--",
                watch_url,
            ]
            try:
                meta_res = youtube_yt._run_ytdlp(
                    youtube_yt.wrap_ytdlp_cmd(meta_cmd),
                    timeout=min(timeout, 30.0),
                    abort_if_blocked=True,
                )
            except (youtube_yt._YtdlpBlocked, subproc.SubprocTimeout, FileNotFoundError):
                break
            for mline in (meta_res.stdout or "").splitlines():
                mline = mline.strip()
                if not mline:
                    continue
                try:
                    raw = json.loads(mline)
                except json.JSONDecodeError:
                    continue
                if isinstance(raw, dict):
                    parsed = _parse_video_json(raw)
                    if parsed is not None:
                        dt = parsed.get("date")
                        if not dt or (from_date <= dt <= to_date):
                            hydrated.append(parsed)
                    break

    return hydrated


def _filter_date_window(
    candidates: Sequence[Dict[str, Any]],
    from_date: str,
    to_date: str,
    *,
    allow_before_from: bool = False,
) -> List[Dict[str, Any]]:
    kept: List[Dict[str, Any]] = []
    for cand in candidates:
        dt = cand.get("date")
        if dt:
            if dt > to_date:
                continue
            if not allow_before_from and dt < from_date:
                continue
        kept.append(cand)
    return kept


def search_podcasts(
    topic: str,
    from_date: str,
    to_date: str,
    *,
    depth: str = "default",
    freshness_mode: Optional[str] = None,
    channels: Optional[Sequence[str]] = None,
    entity_count: int = 1,
    person_run: bool = False,
    person_employer: Optional[str] = None,
    has_person_anchors: bool = True,
    today: Optional[_dt.date] = None,
) -> Dict[str, Any]:
    """Search YouTube for long-form podcast episodes and extract timestamped highlights.

    Returns ``{"items": [...], "error": Optional[str], "meta": {...}}``.
    """
    ssh_host = youtube_yt._ytdlp_ssh_host()
    if not ssh_host and not youtube_yt.is_ytdlp_installed():
        return {"items": [], "error": "yt-dlp not installed", "meta": {"reason": "yt-dlp not installed"}}

    # Skip person runs that have zero identity anchors: matches_person_identity fails closed.
    if person_run and not has_person_anchors:
        _log("Skipping podcasts on person run with no identity anchors")
        return {
            "items": [],
            "error": None,
            "meta": {"checked": 0, "kept": 0, "reason": "skipped: person run has no identity anchors"},
        }

    valid_channels, invalid_channels = parse_podcast_channels(channels, cap=MAX_PODCAST_CHANNELS)
    if invalid_channels:
        _log(f"Ignored invalid podcast channel(s): {', '.join(invalid_channels)}")
    if entity_count > 1 and valid_channels:
        chan_cap = youtube_yt.comparison_share(len(valid_channels), entity_count)
        valid_channels = valid_channels[:chan_cap]

    cache_key = (
        topic, from_date, to_date, depth, freshness_mode,
        tuple(valid_channels), entity_count, person_run, person_employer or "",
        ssh_host or "",
    )
    with _search_cache_lock:
        cached = _search_cache.get(cache_key)
        if cached is not None:
            _log(f"Podcast search cache hit for '{topic}'")
            return cached

    base_count = SEARCH_PLAYLIST_LIMITS.get(depth, SEARCH_PLAYLIST_LIMITS["default"])
    playlist_end = max(3, youtube_yt.comparison_share(base_count, entity_count)) if entity_count > 1 else base_count
    base_vtt_limit = VTT_FETCH_LIMITS.get(depth, VTT_FETCH_LIMITS["default"])
    vtt_limit = youtube_yt.comparison_share(base_vtt_limit, entity_count) if entity_count > 1 else base_vtt_limit
    timeout = youtube_yt._search_timeout()

    queries = build_podcast_queries(topic, person_run=person_run, person_employer=person_employer)
    if not queries:
        return {"items": [], "error": None, "meta": {"checked": 0, "kept": 0}}

    sp = select_sp_filter(from_date, to_date, today=today, evergreen=False)
    _log(f"Searching podcasts for '{topic}' (sp={sp}, count={playlist_end}, depth={depth})")

    with youtube_yt.isolated_youtube_block_scope(), _vtt_fast_fail_scope():
        raw_candidates: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        search_error: Optional[str] = None
        blocked = False

        # Primary search query (person runs with employer fall back to name-only if empty).
        for idx, q in enumerate(queries):
            if idx > 0 and raw_candidates:
                break
            if youtube_yt._youtube_transcripts_blocked() or youtube_yt._lane_out_of_time():
                break
            cands, err, blk = _run_results_search(q, sp=sp, count=playlist_end, timeout=timeout)
            if err and not search_error:
                search_error = err
            if blk:
                blocked = True
            for c in cands:
                if c["video_id"] not in seen_ids:
                    seen_ids.add(c["video_id"])
                    raw_candidates.append(c)

        # Optional two-stage channel lookup when explicit channels were provided.
        if valid_channels and not blocked and not youtube_yt._lane_out_of_time():
            chan_cands = _inspect_channels_two_stage(
                valid_channels, topic=topic, from_date=from_date, to_date=to_date, timeout=timeout,
            )
            for c in chan_cands:
                if c["video_id"] not in seen_ids:
                    seen_ids.add(c["video_id"])
                    raw_candidates.append(c)

        # Apply date window and brand-media noise filter.
        in_window = [
            c for c in _filter_date_window(raw_candidates, from_date, to_date, allow_before_from=False)
            if not _is_brand_media_noise(c.get("channel_name", ""), c.get("channel_id", ""), topic)
        ]

        # Bounded evergreen Long-only fallback ONLY for anchored person_run or evergreen_ok.
        evergreen_used = False
        if (
            not in_window
            and not blocked
            and not youtube_yt._lane_out_of_time()
            and (person_run or freshness_mode == "evergreen_ok")
        ):
            _log(f"No in-window podcast episodes for '{topic}'; running evergreen Long fallback")
            fb_query = queries[-1]
            fb_cands, fb_err, fb_blk = _run_results_search(
                fb_query, sp=SP_ANY_LONG, count=playlist_end, timeout=timeout,
            )
            if fb_blk:
                blocked = True
            if fb_err and not search_error:
                search_error = fb_err
            fb_filtered = [
                c for c in _filter_date_window(fb_cands, from_date, to_date, allow_before_from=True)
                if not _is_brand_media_noise(c.get("channel_name", ""), c.get("channel_id", ""), topic)
            ]
            for c in fb_filtered:
                c["evergreen_fallback"] = True
            in_window = fb_filtered
            evergreen_used = bool(fb_filtered)

        checked_count = len(raw_candidates)

        # Direct HTTPS VTT fetch outside _ytdlp_slots.
        vtt_map, vtt_attempted, vtt_failed = _fetch_vtts_parallel(in_window, vtt_limit=vtt_limit)

        # Extract timestamped highlights and apply entity/topic relevance bar.
        kept_items: List[Dict[str, Any]] = []
        for cand in in_window:
            vtt_raw = vtt_map.get(cand["video_id"], "")
            cues = parse_vtt_cues(vtt_raw) if vtt_raw else []
            ts_highlights, passes, best_mentions = extract_podcast_highlights(
                video_id=cand["video_id"],
                title=cand["title"],
                description=cand["description"],
                duration=cand["duration"],
                chapters=cand["chapters"],
                cues=cues,
                topic=topic,
                channel_name=cand["channel_name"],
            )
            if not passes:
                continue

            plain_highlights = [
                h["text"]
                for h in ts_highlights
                if h.get("text") and not h.get("chapter_only")
            ]
            snippet_parts: List[str] = []
            if ts_highlights:
                top_h = ts_highlights[0]
                prefix = f"[{top_h['timestamp']}"
                if top_h.get("chapter"):
                    prefix += f" - {top_h['chapter']}"
                prefix += "] "
                snippet_parts.append(prefix + top_h["text"])
            elif cand["description"]:
                snippet_parts.append(_clean_quote(cand["description"], max_chars=240))

            transcript_text = " ".join(t for _, t in cues)
            words = transcript_text.split()
            transcript_snippet = (
                " ".join(words[: youtube_yt.TRANSCRIPT_MAX_WORDS])
                if len(words) > youtube_yt.TRANSCRIPT_MAX_WORDS
                else transcript_text
            )

            rel_blob = " ".join(
                part for part in (
                    cand["title"],
                    " ".join(ch["title"] for ch in cand["chapters"]),
                    " ".join(plain_highlights),
                )
                if part
            )
            relevance = max(
                token_overlap_relevance(topic, rel_blob),
                0.55 if ts_highlights else 0.35,
            )

            item_out: Dict[str, Any] = {
                "video_id": cand["video_id"],
                "title": cand["title"],
                "url": cand["url"],
                "channel_name": cand["channel_name"],
                "date": cand["date"],
                "duration": cand["duration"],
                "chapters": cand["chapters"],
                "engagement": cand["engagement"],
                "description": cand["description"],
                "snippet": " ".join(snippet_parts).strip(),
                "transcript_snippet": transcript_snippet,
                "transcript_highlights": plain_highlights,
                "timestamped_highlights": ts_highlights,
                "has_transcript": bool(cues),
                "mention_count": best_mentions,
                "relevance": min(1.0, relevance),
                "why_relevant": f"Podcast: {cand['channel_name']} - {cand['title'][:60]}",
            }
            if cand.get("evergreen_fallback"):
                item_out["evergreen_fallback"] = True
            kept_items.append(item_out)

    # Sort kept episodes by views descending so top episodes lead stream ranks.
    kept_items.sort(key=lambda x: (-(x.get("engagement") or {}).get("views", 0), x.get("title", "")))

    partial_vtt = bool(kept_items and vtt_attempted > 0 and vtt_failed == vtt_attempted and not vtt_map)
    meta: Dict[str, Any] = {
        "checked": checked_count,
        "kept": len(kept_items),
        "vtt_attempted": vtt_attempted,
        "vtt_failed": vtt_failed,
        "blocked": blocked,
        "evergreen_used": evergreen_used,
        "partial_vtt": partial_vtt,
    }
    if not kept_items and not search_error and not blocked:
        meta["reason"] = f"{checked_count} long-form videos checked; 0 matched topic/window"
        _log(meta["reason"])
    else:
        _log(f"Kept {len(kept_items)} podcast episodes ({sum(1 for i in kept_items if i['has_transcript'])}/{len(kept_items)} with transcripts)")

    payload: Dict[str, Any] = {
        "items": kept_items,
        "error": search_error if not kept_items else None,
        "meta": meta,
    }
    with _search_cache_lock:
        _search_cache[cache_key] = payload
    return payload
