"""Read speech from provider text, caption segments and WebVTT cues."""

import html
import re
from itertools import islice

from . import cjk


_TIME = r"(?:[0-9]{2,}:)?[0-9]{2}:[0-9]{2}\.[0-9]{3}"
_TIMING = re.compile(rf"^[ \t]*{_TIME}[ \t]+-->[ \t]+{_TIME}(?:[ \t].*)?$", re.MULTILINE)
_HEADER = re.compile(r"^WEBVTT(?:[ \t].*)?$", re.MULTILINE)
_NON_SPEECH_BLOCK = re.compile(r"^(?:NOTE(?:[ \t]|$)|STYLE$|REGION$)")
_CUE_TAG = re.compile(rf"<(?:/?[a-zA-Z][\w.-]*(?:[ \t][^<>]*)?|{_TIME})>")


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
    for block in re.split(r"\n[ \t]*\n", text):
        lines = block.strip().splitlines()
        if not lines or _NON_SPEECH_BLOCK.match(lines[0].strip()):
            continue
        if timed:
            # A cue may have an arbitrary identifier before its timing line.
            start = next((i for i, line in enumerate(lines) if _TIMING.fullmatch(line)), None)
            if start is None:
                continue
            lines = lines[start + 1:]
        elif _HEADER.fullmatch(lines[0]) or any("-->" in line for line in lines):
            continue
        # Some providers wrap already-untimed caption lines in a WEBVTT header.
        for line in lines:
            if not _TIMING.fullmatch(line):
                spoken = html.unescape(_CUE_TAG.sub("", line)).strip()
                if spoken:
                    words.append(spoken)
    if dedupe_lines:
        words = list(dict.fromkeys(words))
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
