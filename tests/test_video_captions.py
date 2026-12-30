"""The caption adapters pass spoken text, including untimed provider transcripts."""

from unittest.mock import Mock

import pytest

from lib import http, instagram, tiktok, youtube_yt


WRITTEN = "A written description of the coffee grinder."
NOTES = (
    "WEBVTT\nKind: captions\nLanguage: en\n\n"
    "NOTE producer\nThe editor checked 42 cue labels for the coffee grinder video.\n\n"
    "STYLE\n::cue { color: lime; }\n\n"
    "REGION\nid:bottom\nwidth:80%\n\n"
)
CUES = (
    "take-one\n00:01.100 --> 00:04.500 align:start\n"
    "<v Maker><c.red>I weigh</c> the beans &amp; water.</v>\n\n"
    "2\n00:00:05.000 --> 00:00:07.000\n12:30 is when we open.\n"
)


def _tiktok(monkeypatch, payload):
    item = {"video_id": "abc123", "url": "https://www.tiktok.com/@maker/video/123", "text": WRITTEN}
    get = Mock(return_value=payload)
    monkeypatch.setattr(http, "get", get)
    result = tiktok.fetch_captions([item], "dummy")
    get.assert_called_once()
    return result["abc123"], bool(item.get("caption_is_transcript"))


def test_youtube_reads_cue_text_instead_of_file_metadata():
    vtt = "\ufeff" + (NOTES + CUES).replace("\n", "\r\n")
    assert youtube_yt._clean_vtt(vtt) == "I weigh the beans & water. 12:30 is when we open."
    assert youtube_yt._clean_vtt(NOTES) == ""


def test_youtube_notes_only_can_use_the_existing_caption_rescue(monkeypatch, tmp_path):
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
    monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", lambda *args, **kwargs: NOTES)
    rescue = Mock(return_value="The fallback found the spoken caption.")
    monkeypatch.setattr(youtube_yt, "_sc_fetch_transcript", rescue)
    assert youtube_yt.fetch_transcript("abc123", str(tmp_path), token="dummy") == rescue.return_value
    rescue.assert_called_once_with("abc123", "dummy")


@pytest.mark.parametrize("ssh", [False, True])
def test_youtube_tries_free_direct_captions_for_a_notes_only_download(monkeypatch, tmp_path, ssh):
    monkeypatch.setattr(youtube_yt, "_ytdlp_ssh_host", lambda: "local-test" if ssh else None)
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: True)
    download = "_fetch_transcript_ytdlp_via_ssh" if ssh else "_fetch_transcript_ytdlp"
    monkeypatch.setattr(youtube_yt, download, Mock(return_value=NOTES))
    direct = Mock(return_value=NOTES + CUES)
    rescue = Mock(return_value="Unexpected paid rescue.")
    monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", direct)
    monkeypatch.setattr(youtube_yt, "_sc_fetch_transcript", rescue)
    assert youtube_yt.fetch_transcript("abc123", str(tmp_path), token="dummy") == (
        "I weigh the beans & water. 12:30 is when we open."
    )
    direct.assert_called_once()
    rescue.assert_not_called()


@pytest.mark.parametrize(("payload", "caption", "spoken"), [
    ({"transcript": NOTES + CUES}, "I weigh the beans & water. 12:30 is when we open.", True),
    ({"transcript": NOTES}, WRITTEN, False),
    ({"transcript": "12:30 is when we open."}, "12:30 is when we open.", True),
    ({"transcript": "WEBVTT\n \t\n12:30 is when we open."}, "12:30 is when we open.", True),
    ({"transcript": (NOTES + CUES).splitlines()}, "I weigh the beans & water. 12:30 is when we open.", True),
    ({"transcript": [None, {"text": "The burrs are quieter.", "start": 2}, {"text": 17}]},
     "The burrs are quieter.", True),
    ({"transcript": "", "transcript_with_timestamp": [{"start": 1, "end": 2, "text": "I weigh the beans."}]},
     "I weigh the beans.", True),
])
def test_tiktok_keeps_spoken_words_from_the_returned_page(monkeypatch, payload, caption, spoken):
    assert _tiktok(monkeypatch, payload) == (caption, spoken)


@pytest.mark.parametrize(("transcripts", "expected", "spoken"), [
    ([{"text": " \t "}], WRITTEN, False),
    ([None, {"text": "  "}, {"text": 27}], WRITTEN, False),
    ([{"text": "First burr setting."}, {"text": 27}, {"text": "Second burr setting."}],
     "First burr setting. Second burr setting.", True),
    ([{"text": None, "transcript_with_timestamp": [{"start": 0, "end": 1, "text": "I weigh the beans."}]}],
     "I weigh the beans.", True),
])
def test_instagram_retains_the_description_until_it_has_speech(monkeypatch, transcripts, expected, spoken):
    item = {"video_id": "abc123", "url": "https://www.instagram.com/reel/abc123/", "text": WRITTEN}
    get = Mock(return_value={"transcripts": transcripts})
    monkeypatch.setattr(http, "get", get)
    assert instagram.fetch_captions([item], "dummy")["abc123"] == expected
    assert bool(item.get("caption_is_transcript")) == spoken
    get.assert_called_once()


@pytest.mark.parametrize("source", [instagram, tiktok])
def test_reusing_a_video_keeps_its_spoken_caption_without_refetching(monkeypatch, source):
    speech = "I change the grind when the beans are fresh."
    response = {"transcripts": [{"text": speech}]} if source is instagram else {"transcript": speech}
    item = {"video_id": "abc123", "url": "https://example.com/clip", "text": WRITTEN}
    get = Mock(side_effect=[response, {}])
    monkeypatch.setattr(http, "get", get)
    for _ in range(2):
        assert source.fetch_captions([item], "dummy")["abc123"] == speech
        assert item["caption_is_transcript"]
    get.assert_called_once()


def test_the_caption_budget_preserves_original_mixed_script_words(monkeypatch):
    text = "磨豆机Model42研磨颗粒比较均匀"
    monkeypatch.setattr(tiktok, "CAPTION_MAX_WORDS", 4)
    assert _tiktok(monkeypatch, {"transcript": text}) == ("磨豆机Model42研磨...", True)


def _vtt(*cues):
    return "WEBVTT\n\n" + "\n\n".join(f"00:{start} --> 00:{end}\n{text}" for start, end, text in cues)


def test_youtube_keeps_speech_that_repeats_later_in_the_video():
    vtt = _vtt(
        ("00:01.000", "00:02.000", "Should you buy the first one?"),
        ("00:02.000", "00:03.000", "No."),
        ("00:05.000", "00:06.000", "No."),
        ("00:06.000", "00:07.000", "Should you buy the second one?"),
        ("00:07.000", "00:08.000", "No."),
    )
    assert youtube_yt._clean_vtt(vtt) == (
        "Should you buy the first one? No. No. Should you buy the second one? No."
    )


def test_youtube_keeps_a_line_said_again_after_the_screen_was_cleared():
    vtt = _vtt(
        ("00:01.000", "00:02.000", "No."),
        ("00:02.000", "00:02.010", "No."),
        ("00:02.010", "00:04.000", " "),
        ("00:04.000", "00:05.000", "No."),
        ("00:05.000", "00:05.010", "No."),
    )
    assert youtube_yt._clean_vtt(vtt) == "No. No."


def test_youtube_removes_the_lines_a_rolling_cue_carries_over():
    # The layout of YouTube's automatic captions: word timings, 10 ms carry cues
    # and a space standing in for the empty second line.
    rolling = _vtt(
        ("00:01.000", "00:03.000", " \nwe<00:00:01.500><c> weigh</c>"),
        ("00:03.000", "00:03.010", "we weigh\n "),
        ("00:03.010", "00:05.000", "we weigh\nthe<00:00:03.500><c> beans</c>"),
        ("00:05.000", "00:05.010", "the beans\n "),
        ("00:05.010", "00:09.000", "the beans\nand<00:00:07.500><c> water</c>"),
    )
    assert youtube_yt._clean_vtt(rolling) == "we weigh the beans and water"
    two_line = _vtt(
        ("00:01.000", "00:03.000", "we weigh\nthe beans"),
        ("00:02.000", "00:04.000", "the beans\nand water"),
        ("00:04.000", "00:06.000", "the beans\nand water\nevery day"),
    )
    assert youtube_yt._clean_vtt(two_line) == "we weigh the beans and water every day"


def test_youtube_keeps_the_words_under_a_blank_caption_line():
    vtt = _vtt(
        ("00:01.000", "00:03.000", " \nwe<00:00:01.500><c> weigh</c>"),
        ("00:05.000", "00:07.000", " \nthe<00:00:05.500><c> beans</c>"),
    )
    assert youtube_yt._clean_vtt(vtt) == "we weigh the beans"


@pytest.mark.parametrize("next_cue_id", ["", "second cue\n"])
@pytest.mark.parametrize("separator", [" \t\n", " \t\n \n"])
def test_youtube_recognizes_whitespace_separators_before_the_next_cue(next_cue_id, separator):
    vtt = (
        "WEBVTT\n\n"
        "first cue\n00:01.000 --> 00:03.000\nwe weigh\n \nthe beans\n"
        f"{separator}{next_cue_id}"
        "00:03.000 --> 00:04.000\nthe beans\nand water"
    )

    assert youtube_yt._clean_vtt(vtt) == "we weigh the beans and water"


@pytest.mark.parametrize(("before_cues", "between_cues"), [
    ("", "NOTE editor\nSpelling checked.\n\n"),
    ("STYLE\n::cue { color: lime; }\n\n", ""),
    ("REGION\nid:bottom\nwidth:80%\n\n", ""),
])
def test_youtube_ignores_non_speech_blocks_at_empty_line_boundaries(before_cues, between_cues):
    vtt = (
        "WEBVTT\nKind: captions\nLanguage: en\n\n"
        f"{before_cues}"
        "first cue\n00:01.000 --> 00:03.000\nwe weigh\n \nthe beans\n\n"
        f"{between_cues}"
        "second cue\n00:03.000 --> 00:04.000\nthe beans\nand water"
    )

    assert youtube_yt._clean_vtt(vtt) == "we weigh the beans and water"


@pytest.mark.parametrize("speech", [
    "NOTE the grind setting.",
    "STYLE\nThat is the menu title.",
    "REGION\nThat is the section heading.",
])
def test_caption_adapters_keep_spoken_block_keywords_after_a_space_only_line(monkeypatch, speech):
    vtt = _vtt(
        ("00:01.000", "00:03.000", f"Read the label.\n \n{speech}"),
        ("00:03.000", "00:04.000", "Try the next setting."),
    )
    expected = f"Read the label. {' '.join(speech.split())} Try the next setting."

    assert youtube_yt._clean_vtt(vtt) == expected
    assert _tiktok(monkeypatch, {"transcript": vtt}) == (expected, True)
