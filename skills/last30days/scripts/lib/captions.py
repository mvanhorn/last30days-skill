"""Read speech from provider text, caption segments and WebVTT cues."""

import html
import re
from itertools import islice

from . import cjk


_TIME = r"(?:[0-9]{2,}:)?[0-9]{2}:[0-9]{2}\.[0-9]{3}"
_TIMING = re.compile(rf"^[ \t]*{_TIME}[ \t]+-->[ \t]+{_TIME}(?:[ \t].*)?$", re.MULTILINE)
_NON_SPEECH_BLOCK = re.compile(r"^[ \t]*(?:NOTE(?:[ \t].*)?|STYLE[ \t]*|REGION[ \t]*)$", re.MULTILINE)
# Space-only lines can be cue text. Treat them as separators before a
# recognized block header or cue timing with an optional cue identifier.
_CUE_SEPARATOR = re.compile(
    rf"\n{{2,}}|\n[ \t]+\n(?={_NON_SPEECH_BLOCK.pattern}|(?:[^\n]+\n)?{_TIMING.pattern})",
    re.MULTILINE,
)
_UNTIMED_BLOCK_SEPARATOR = re.compile(r"\n[ \t]*\n")
_HEADER = re.compile(r"^WEBVTT(?:[ \t].*)?$", re.MULTILINE)
_CUE_TAG = re.compile(rf"<(?:/?[a-zA-Z][\w.-]*(?:[ \t][^<>]*)?|{_TIME})>")


def _seconds(stamp: str) -> float:
    total = 0.0
    for part in stamp.split(":"):
        total = total * 60 + float(part)
    return total


def transcript_text(value: object, *, dedupe_lines: bool = False) -> str:
    """Return caption words in source order, keeping a plaintext response intact."""
    if isinstance(value, list):
        parts = []
        for segment in value:
            part = segment.get("text") if isinstance(segment, dict) else segment
            if isinstance(part, str):
                parts.append(part)
        value = "\n".join(parts)
    if not isinstance(value, str):
        return ""

    text = value.strip().removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    timed = _TIMING.search(text) is not None
    if not timed and not _HEADER.match(text):
        return " ".join(text.split())

    words = []
    previous, previous_end = [], 0.0
    separator = _CUE_SEPARATOR if timed else _UNTIMED_BLOCK_SEPARATOR
    for block in separator.split(text):
        lines = block.strip().splitlines()
        if not lines or _NON_SPEECH_BLOCK.match(lines[0].strip()):
            continue
        start = end = 0.0
        if timed:
            # A cue may have an arbitrary identifier before its timing line.
            timing = next((i for i, line in enumerate(lines) if _TIMING.fullmatch(line)), None)
            if timing is None:
                continue
            start, end = (_seconds(stamp) for stamp in lines[timing].split()[:3:2])
            lines = lines[timing + 1:]
        elif _HEADER.fullmatch(lines[0]) or any("-->" in line for line in lines):
            continue
        # Some providers wrap already-untimed caption lines in a WEBVTT header.
        cue = []
        for line in lines:
            if not _TIMING.fullmatch(line):
                spoken = html.unescape(_CUE_TAG.sub("", line)).strip()
                if spoken:
                    cue.append(spoken)
        if dedupe_lines:
            # Rolling captions open a cue with the lines still on screen from the last one.
            overlap = min(len(previous), len(cue)) if start <= previous_end else 0
            while overlap and previous[-overlap:] != cue[:overlap]:
                overlap -= 1
            previous, previous_end = cue, end
            cue = cue[overlap:]
        words.extend(cue)
    return " ".join(" ".join(words).split())


def limit_words(text: str, limit: int) -> str:
    """Clip the caption at its source word or character boundary."""
    extra = next(islice(cjk.caption_word_spans(text), limit, None), None)
    return text if extra is None else text[:extra[0]].rstrip() + "..."


def prepare_shortform_captions(items: list[dict], word_limit: int) -> tuple[dict[str, str], list[dict]]:
    """Keep known speech and seed the remaining videos with their written descriptions."""
    captions = {}
    pending = []
    for item in items:
        video_id = item["video_id"]
        spoken = item.get("caption_snippet")
        if item.get("caption_is_transcript") and isinstance(spoken, str) and spoken.strip():
            captions[video_id] = spoken
            continue
        item.pop("caption_is_transcript", None)
        pending.append(item)
        description = item.get("text")
        if isinstance(description, str) and description.strip():
            caption = limit_words(description, word_limit)
            item["caption_snippet"] = caption
            captions[video_id] = caption
    return captions, pending
