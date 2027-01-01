"""Unit tests for skills/last30days/scripts/lib/podcasts.py."""

from __future__ import annotations

import datetime as _dt
import json
import threading
import time
import urllib.error
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from lib import podcasts, subproc, youtube_yt


@pytest.fixture(autouse=True)
def _no_podcasts_network():
    """Adapter tests stub yt-dlp directly and exercise search_podcasts."""
    yield


def _make_video(
    video_id: str = "abc123XYZ01",
    *,
    title: str = "Can Muse Replace the iPhone? With Meta's Andrew Bosworth and Alan Dye",
    channel: str = "Bloomberg Podcasts",
    channel_id: str = "UCBloombergPods0000001",
    upload_date: str = "20261203",
    duration: int = 3384,
    views: int = 48678,
    likes: int = 1420,
    comments: int = 190,
    description: str = "Mark Gurman talks with Alan Dye on leaving Apple.",
    chapters: List[Dict[str, Any]] | None = None,
    subtitles: Dict[str, Any] | None = None,
    automatic_captions: Dict[str, Any] | None = None,
    live_status: str = "not_live",
) -> Dict[str, Any]:
    return {
        "id": video_id,
        "title": title,
        "channel": channel,
        "channel_id": channel_id,
        "upload_date": upload_date,
        "duration": duration,
        "view_count": views,
        "like_count": likes,
        "comment_count": comments,
        "description": description,
        "chapters": chapters if chapters is not None else [
            {"title": "Mark Gurman intro", "start_time": 0, "end_time": 495},
            {"title": "Alan on leaving Apple", "start_time": 495, "end_time": 900},
            {"title": "Can Muse replace the iPhone?", "start_time": 900, "end_time": 1800},
        ],
        "subtitles": subtitles or {},
        "automatic_captions": automatic_captions if automatic_captions is not None else {
            "en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?v=abc123XYZ01&lang=en"}],
            "en-orig": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?v=abc123XYZ01&lang=en-orig"}],
        },
        "live_status": live_status,
    }


SAMPLE_VTT = """WEBVTT
Kind: captions
Language: en

00:08:15.000 --> 00:08:20.000
Leaving Apple after twenty years was the hardest creative call I ever made.

00:08:20.000 --> 00:08:26.000
Leaving Apple after twenty years was the hardest creative call I ever made.
We wanted to ship spatial interfaces faster than Apple's annual hardware cycle.

00:08:26.000 --> 00:08:32.000
Inside Apple the design studio operated on five-year horizons.
"""


@pytest.fixture(autouse=True)
def _clean_state():
    podcasts.reset_search_cache()
    youtube_yt.reset_transcript_fetch_stats()
    yield
    podcasts.reset_search_cache()
    youtube_yt.reset_transcript_fetch_stats()


def test_podcast_timeout_does_not_poison_either_cache():
    from lib import health, pipeline, schema

    kwargs = dict(topic="chip design", source="podcasts", config={}, depth="quick",
                  date_range=("2026-11-01", "2026-11-28"), runtime=None, mock=False,
                  subquery=schema.SubQuery(label="primary", search_query="chip design",
                                           ranking_query="chips", sources=["podcasts"]))
    with patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
            patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)), \
            patch.object(podcasts, "_run_results_search", return_value=([], "search timed out", False)) as search, \
            pipeline.fetch_memo.run_scope():
        _, artifact = pipeline._retrieve_stream_impl(**kwargs)
        search.reset_mock()
        pipeline._retrieve_stream_impl(**kwargs)
        assert search.called
        assert artifact["_source_outcome"]["state"] == health.TIMEOUT


def test_channel_episode_survives_search_timeout_without_caching_partial_result():
    from lib import pipeline, schema

    episode = podcasts._parse_video_json(_make_video(
        title="Deep Dive on Apple Silicon", channel="Acquired", automatic_captions={},
    ))
    kwargs = dict(topic="Apple", source="podcasts", config={"_podcast_channels": ["AcquiredFM"]},
                  depth="quick", date_range=("2026-11-06", "2026-12-06"), runtime=None, mock=False,
                  subquery=schema.SubQuery(label="primary", search_query="Apple",
                                           ranking_query="Apple", sources=["podcasts"]))
    with (
        patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
        patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)),
        patch.object(podcasts, "_run_results_search", return_value=([], "search timed out", False)) as search,
        patch.object(podcasts, "_inspect_channels_two_stage", return_value=[episode]),
        patch.object(podcasts, "_fetch_vtts_parallel", return_value=({}, 0, 0)),
        pipeline.fetch_memo.run_scope(),
    ):
        items, artifact = pipeline._retrieve_stream_impl(**kwargs)
        assert len(items) == 1
        assert artifact["_source_outcome"]["state"] == schema.PARTIAL
        assert "timed out" in artifact["_source_outcome"]["detail"]
        search.reset_mock()
        pipeline._retrieve_stream_impl(**kwargs)
        assert search.called


class TestSpFilterSelection:
    def test_recent_windows_use_long_plus_date(self):
        today = _dt.date(2026, 12, 6)
        assert podcasts.select_sp_filter("2026-12-01", "2026-12-06", today=today) == podcasts.SP_WEEK_LONG
        assert podcasts.select_sp_filter("2026-11-06", "2026-12-06", today=today) == podcasts.SP_MONTH_LONG
        assert podcasts.select_sp_filter("2026-06-01", "2026-12-06", today=today) == podcasts.SP_YEAR_LONG
        assert podcasts.select_sp_filter("2024-01-01", "2026-12-06", today=today) == podcasts.SP_ANY_LONG

    def test_historical_as_of_drops_relative_month_filter(self):
        today = _dt.date(2026, 12, 6)
        # More than 1 year old -> EgQQARgC
        assert podcasts.select_sp_filter("2025-10-16", "2025-11-15", today=today) == podcasts.SP_ANY_LONG
        # Within 1 year old but >2 days lag -> EgYIBRABGAI= (Year+Long)
        assert podcasts.select_sp_filter("2026-02-01", "2026-03-01", today=today) == podcasts.SP_ANY_LONG
        # Evergreen always uses EgQQARgC
        assert podcasts.select_sp_filter("2026-11-06", "2026-12-06", today=today, evergreen=True) == podcasts.SP_ANY_LONG


class TestChannelValidation:
    def test_accepts_handles_and_channel_ids_and_rejects_injection(self):
        valid, invalid = podcasts.parse_podcast_channels([
            "@AcquiredFM",
            "lexfridman",
            "UC_x5XG1OV2P6uZZ5FSM9Ttw",
            "@AcquiredFM",  # duplicate
            "--exec=evil",
            "https://youtube.com/@foo",
            "bad space",
            "@fourth_capped",
        ])
        assert valid == ["@AcquiredFM", "@lexfridman", "UC_x5XG1OV2P6uZZ5FSM9Ttw"]
        assert invalid == ["--exec=evil", "https://youtube.com/@foo", "bad space"]


class TestVttSelectionAndParsing:
    def test_prefers_manual_subtitles_then_orig_before_plain_lang(self):
        vid = _make_video()
        assert podcasts.select_vtt_caption_url(vid) == "https://www.youtube.com/api/timedtext?v=abc123XYZ01&lang=en-orig"

        vid_manual = _make_video(
            subtitles={"en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?v=abc123XYZ01&kind=manual"}]},
        )
        assert podcasts.select_vtt_caption_url(vid_manual).endswith("kind=manual")

    def test_rejects_disallowed_ssrf_caption_urls(self):
        bad_urls = [
            "http://www.youtube.com/api/timedtext?v=1",
            "https://127.0.0.1/timedtext.vtt",
            "https://169.254.169.254/latest/meta-data/",
            "https://evil.example.com/captions.vtt",
            "https://www.youtube.com:8443/api/timedtext?v=1",
        ]
        for bad in bad_urls:
            vid = _make_video(subtitles={}, automatic_captions={"en-orig": [{"ext": "vtt", "url": bad}]})
            assert podcasts.select_vtt_caption_url(vid) is None

    def test_parse_vtt_cues_deduplicates_rolling_lines(self):
        cues = podcasts.parse_vtt_cues(SAMPLE_VTT)
        assert len(cues) == 3
        assert cues[0][0] == 495
        assert "hardest creative call" in cues[0][1]
        assert "spatial interfaces" in cues[1][1]
        assert "hardest creative call" not in cues[1][1]

    @pytest.mark.parametrize("speech", ["2026", "NOTE the price", "STYLES change", "REGIONAL models"])
    def test_keeps_spoken_cue_text_but_not_block_headers_or_ids(self, speech):
        cues = podcasts.parse_vtt_cues(f"""WEBVTT

NOTE editor
Check the transcript.

17
00:00:10.000 --> 00:00:12.000
{speech}

18
00:00:12.000 --> 00:00:14.000
Next question.
""")
        assert cues == [(10, speech), (12, "Next question.")]

    def test_keeps_speech_after_a_space_only_caption_line(self):
        cues = podcasts.parse_vtt_cues(
            "WEBVTT\n\n00:10.000 --> 00:12.000\nLaunch year\n \n2026\n"
            " \n18\n00:12.000 --> 00:14.000\nNext question.\n"
        )
        assert cues == [(10, "Launch year 2026"), (12, "Next question.")]

    def test_timestamp_url_clamps_out_of_bounds_values(self):
        assert podcasts.build_timestamp_url("abc123XYZ01", -50, duration=3000) == "https://www.youtube.com/watch?v=abc123XYZ01&t=0s"
        assert podcasts.build_timestamp_url("abc123XYZ01", 9999, duration=3000) == "https://www.youtube.com/watch?v=abc123XYZ01&t=3000s"

    @pytest.mark.parametrize("second_mention", [False, True])
    def test_rolling_two_line_captions_do_not_inflate_topic_mentions(self, second_mention):
        vtt = """WEBVTT

00:00:10.000 --> 00:00:12.000
Today we discuss hardware.
Apple added a new chip.

00:00:12.000 --> 00:00:14.000
Apple added a new chip.
Then we covered laptops.

00:00:14.000 --> 00:00:16.000
Then we covered laptops.
We finished with gaming news.
"""
        if second_mention:
            vtt += """
00:00:25.000 --> 00:00:28.000
Apple also improved battery life.
"""
        cues = podcasts.parse_vtt_cues(vtt)
        assert cues[:3] == [
            (10, "Today we discuss hardware. Apple added a new chip."),
            (12, "Then we covered laptops."),
            (14, "We finished with gaming news."),
        ]
        _, passes, mentions = podcasts.extract_podcast_highlights(
            video_id="abc123XYZ01",
            title="Weekly tech roundup",
            description="",
            duration=2400,
            chapters=[],
            cues=cues,
            topic="Apple",
        )
        assert mentions == (2 if second_mention else 1)
        assert passes is second_mention

    @pytest.mark.parametrize(("next_start", "timestamp"), [
        ("00:01:00.000", 60),
        ("00:00:12.400", 12),
        ("00:00:12.900", 13),
    ])
    def test_repeated_line_after_caption_gap_is_a_separate_mention(self, next_start, timestamp):
        cues = podcasts.parse_vtt_cues(f"""WEBVTT

00:00:10.000 --> 00:00:12.100
Today we discuss hardware.
Apple added a new chip.

{next_start} --> 00:01:04.000
Apple added a new chip.
Now we discuss its performance.
""")
        assert cues == [
            (10, "Today we discuss hardware. Apple added a new chip."),
            (timestamp, "Apple added a new chip. Now we discuss its performance."),
        ]

    def test_novel_repeat_after_carried_line_stays_a_mention(self):
        cues = podcasts.parse_vtt_cues("""WEBVTT

00:00:10.000 --> 00:00:12.000
Context
Apple

00:00:11.000 --> 00:00:13.000
Apple
Apple
""")
        assert cues == [
            (10, "Context Apple"),
            (11, "Apple"),
        ]
        _, passes, mentions = podcasts.extract_podcast_highlights(
            video_id="abc123XYZ01",
            title="Weekly tech roundup",
            description="",
            duration=2400,
            chapters=[],
            cues=cues,
            topic="Apple",
        )
        assert mentions == 2
        assert passes is True

    def test_suffix_only_cue_without_new_lines_is_dropped(self):
        cues = podcasts.parse_vtt_cues("""WEBVTT

00:00:10.000 --> 00:00:12.000
The hardest creative call of the year

00:00:12.000 --> 00:00:14.000
of the year
""")
        assert cues == [(10, "The hardest creative call of the year")]


class TestNoiseSponsorAndHighlightExtraction:
    def test_apple_music_noise_dropped_for_apple_but_allowed_for_apple_music_or_zane_lowe(self):
        assert podcasts._is_brand_media_noise("Apple Music", "", "Apple") is True
        assert podcasts._is_brand_media_noise("Apple Music", "", "Apple Music") is False
        assert podcasts._is_brand_media_noise("Apple Music", "", "Zane Lowe") is False
        # Broad news/sports networks are NOT blanket-banned (1140s floor handles short clips).
        assert podcasts._is_brand_media_noise("ESPN", "", "49ers") is False
        assert podcasts._is_brand_media_noise("CNN", "", "AI regulation") is False

    def test_sponsor_read_window_and_unclustered_mentions_rejected(self):
        # Topic mentioned ONLY inside a sponsor window [-30s, +90s] -> rejected.
        sponsor_vtt = """WEBVTT

00:10:00.000 --> 00:10:05.000
This episode is brought to you by Stripe. Use promo code POD for 20 percent off.

00:10:40.000 --> 00:10:45.000
Stripe makes billing effortless for every startup founder listening today.

00:11:15.000 --> 00:11:20.000
Go check out Stripe right now with our special offer for our listeners.
"""
        cues = podcasts.parse_vtt_cues(sponsor_vtt)
        highlights, passes, mentions = podcasts.extract_podcast_highlights(
            video_id="vidSponsor01",
            title="Weekly Tech Roundup",
            description="General startup chat.",
            duration=3600,
            chapters=[],
            cues=cues,
            topic="Stripe",
        )
        assert passes is False
        assert highlights == []
        assert mentions == 0

        # Two isolated mentions 60 minutes apart (not within 120s cluster window) -> rejected.
        scattered_vtt = """WEBVTT

00:05:00.000 --> 00:05:05.000
Someone briefly mentioned Stripe in passing earlier today.

01:05:00.000 --> 01:05:05.000
An hour later Stripe came up in a side remark.
"""
        cues_sc = podcasts.parse_vtt_cues(scattered_vtt)
        _, passes_sc, mentions_sc = podcasts.extract_podcast_highlights(
            video_id="vidScat0001",
            title="Random Founder Chat",
            description="Unrelated episode.",
            duration=4800,
            chapters=[],
            cues=cues_sc,
            topic="Stripe",
        )
        assert passes_sc is False
        assert mentions_sc == 1

    def test_clustered_vtt_mentions_and_chapters_only_both_work(self):
        # Captions-only episode with clustered mentions inside 120s
        clustered_vtt = """WEBVTT

00:22:00.000 --> 00:22:05.000
Let's talk about OpenClaw and how it cut its CI bill by ninety five percent.

00:22:30.000 --> 00:22:35.000
With OpenClaw the agent pipeline runs multiplayer verification in parallel.
"""
        cues = podcasts.parse_vtt_cues(clustered_vtt)
        hl, passes, mentions = podcasts.extract_podcast_highlights(
            video_id="vidOpenClaw1",
            title="Infrastructure Deep Dive",
            description="",
            duration=3600,
            chapters=[],
            cues=cues,
            topic="OpenClaw",
        )
        assert passes is True
        assert mentions == 2
        assert hl[0]["url"] == "https://www.youtube.com/watch?v=vidOpenClaw1&t=1320s"
        assert hl[0]["timestamp"] == "22:00"

        # Chapters-only episode (no captions)
        hl_ch, passes_ch, _ = podcasts.extract_podcast_highlights(
            video_id="vidChapOnly1",
            title="Design Leadership Special",
            description="",
            duration=3400,
            chapters=[{"title": "Alan on leaving Apple", "start_seconds": 495, "end_seconds": 900, "url": "https://www.youtube.com/watch?v=vidChapOnly1&t=495s"}],
            cues=[],
            topic="Apple",
        )
        assert passes_ch is True
        assert hl_ch[0]["url"] == "https://www.youtube.com/watch?v=vidChapOnly1&t=495s"
        assert hl_ch[0]["chapter"] == "Alan on leaving Apple"


class TestSearchPodcastsEndToEnd:
    def test_happy_path_filters_apple_music_and_propagates_context_outside_ytdlp_slots(self):
        good = _make_video(video_id="goodPod0001")
        apple_music = _make_video(
            video_id="badMusic001",
            title="Slayyyter: Zane Lowe Interview",
            channel="Apple Music",
            chapters=[],
        )
        short_clip = _make_video(video_id="shortClip01", duration=600)
        live_stream = _make_video(video_id="liveStrm001", live_status="is_live")

        stdout = "\n".join(json.dumps(v) for v in (good, apple_music, short_clip, live_stream))
        fake_res = subproc.SubprocResult(returncode=0, stdout=stdout, stderr="")

        observed_worker_ctx: Dict[str, Any] = {}

        def fake_read_transcript(req, timeout):
            # Verify worker runs on a daemon thread, outside _ytdlp_slots, and inherits contextvars.
            observed_worker_ctx["daemon"] = threading.current_thread().daemon
            observed_worker_ctx["deadline"] = youtube_yt._lane_deadline()
            observed_worker_ctx["ssh_host"] = youtube_yt._ytdlp_ssh_host()
            # Acquire both _ytdlp_slots inside VTT worker to prove VTT worker does NOT hold one.
            a1 = youtube_yt._ytdlp_slots.acquire(blocking=False)
            a2 = youtube_yt._ytdlp_slots.acquire(blocking=False)
            if a1:
                youtube_yt._ytdlp_slots.release()
            if a2:
                youtube_yt._ytdlp_slots.release()
            observed_worker_ctx["both_ytdlp_slots_free"] = a1 and a2
            return SAMPLE_VTT

        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", return_value=fake_res) as mock_ytdlp,
            patch.object(youtube_yt, "_read_transcript_url", side_effect=fake_read_transcript),
            youtube_yt.ssh_host_scope("my-yt-box"),
            youtube_yt.sc_spend_until(lambda: False, return_deadline=time.monotonic() + 60.0),
        ):
            out = podcasts.search_podcasts(
                "Apple",
                "2026-11-06",
                "2026-12-06",
                today=_dt.date(2026, 12, 6),
            )

        assert len(out["items"]) == 1
        item = out["items"][0]
        assert item["video_id"] == "goodPod0001"
        assert item["url"] == "https://www.youtube.com/watch?v=goodPod0001"
        assert item["duration"] == 3384
        assert "duration" not in item["engagement"]
        assert item["has_transcript"] is True
        assert item["timestamped_highlights"][0]["url"] == "https://www.youtube.com/watch?v=goodPod0001&t=495s"
        assert "[08:15 - Alan on leaving Apple]" in item["snippet"]

        # Context propagation and daemon-thread assertions.
        assert observed_worker_ctx["daemon"] is True
        assert observed_worker_ctx["deadline"] is not None
        assert observed_worker_ctx["ssh_host"] == "my-yt-box"
        assert observed_worker_ctx["both_ytdlp_slots_free"] is True

        # yt-dlp command includes "--" before URL and does not touch YouTube transcript stats.
        called_cmd = mock_ytdlp.call_args[0][0]
        assert "--" in called_cmd
        assert youtube_yt.get_transcript_fetch_stats() == {
            "attempts": 0, "failures": 0, "target": 0, "blocked": 0, "sc_rescued": 0,
            "skipped": 0,
        }

    def test_unspaced_cjk_title_matches_topic(self):
        video = _make_video(
            video_id="cjkPod00001",
            title="苹果公司最新动态",
            chapters=[],
            automatic_captions={},
        )
        off_topic = _make_video(
            video_id="cjkPod00002",
            title="菠萝种植技巧",
            chapters=[],
            automatic_captions={},
        )
        fake_res = subproc.SubprocResult(
            returncode=0,
            stdout="\n".join(json.dumps(v) for v in (video, off_topic)),
            stderr="",
        )

        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", return_value=fake_res),
        ):
            out = podcasts.search_podcasts(
                "苹果", "2026-11-06", "2026-12-06",
                today=_dt.date(2026, 12, 6),
            )

        assert [item["video_id"] for item in out["items"]] == ["cjkPod00001"]

    def test_mixed_cjk_topic_preserves_latin_word_boundaries(self):
        terms = podcasts._extract_topic_terms("AI 苹果")
        assert podcasts._text_matches_topic("AI 苹果公司发布会", "AI 苹果", terms) is True
        assert podcasts._text_matches_topic("OpenAI 苹果发布会", "AI 苹果", terms) is False

    def test_person_run_evergreen_fallback_and_as_of_upper_bound(self):
        older = _make_video(
            video_id="oldGuest001",
            title="Meet Guryan Tighe - Unmasking Fear",
            channel="The Beach Speaks",
            upload_date="20260414",
            chapters=[{"title": "Meet Guryan Tighe at Acme", "start_time": 120, "end_time": 600}],
            automatic_captions={},
        )
        future_after_to = _make_video(
            video_id="futureEp001",
            title="Guryan Tighe 2027 Interview",
            channel="Future Show",
            upload_date="20261220",
            chapters=[],
            automatic_captions={},
        )
        empty_res = subproc.SubprocResult(returncode=0, stdout="", stderr="")
        fb_res = subproc.SubprocResult(
            returncode=0,
            stdout="\n".join(json.dumps(v) for v in (older, future_after_to)),
            stderr="",
        )

        # Anchored person run triggers EgQQARgC fallback and drops post-to_date episodes.
        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", side_effect=[empty_res, fb_res]),
        ):
            out = podcasts.search_podcasts(
                "Guryan Tighe",
                "2026-11-06",
                "2026-12-06",
                freshness_mode="balanced_recent",
                person_run=True,
                has_person_anchors=True,
                today=_dt.date(2026, 12, 6),
            )
        assert [i["video_id"] for i in out["items"]] == ["oldGuest001"]
        assert out["items"][0]["evergreen_fallback"] is True

        # Empty-anchor person run skips yt-dlp completely.
        podcasts.reset_search_cache()
        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp") as mock_skip,
        ):
            out_skip = podcasts.search_podcasts(
                "Guryan Tighe",
                "2026-11-06",
                "2026-12-06",
                person_run=True,
                has_person_anchors=False,
            )
        assert out_skip["items"] == []
        mock_skip.assert_not_called()

        # Non-person balanced_recent run does NOT leak evergreen fallback.
        podcasts.reset_search_cache()
        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", return_value=empty_res) as mock_non_person,
        ):
            out_np = podcasts.search_podcasts(
                "Palmer Luckey",
                "2026-11-06",
                "2026-12-06",
                freshness_mode="balanced_recent",
                person_run=False,
                today=_dt.date(2026, 12, 6),
            )
        assert out_np["items"] == []
        assert mock_non_person.call_count == 1

    def test_vtt_429_fast_fails_per_run_and_403_is_per_video_and_isolated_from_youtube_block(self):
        v1 = _make_video(video_id="vid429_0001")
        v2 = _make_video(video_id="vid429_0002")
        stdout = "\n".join(json.dumps(v) for v in (v1, v2))
        fake_res = subproc.SubprocResult(returncode=0, stdout=stdout, stderr="")

        calls = 0

        def fake_429(req, timeout):
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)

        # Force sequential slot acquisition by setting _VTT_FETCH_SLOTS to 1 for deterministic 429 fast-fail check.
        with (
            patch.object(podcasts, "_VTT_FETCH_SLOTS", threading.Semaphore(1)),
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", return_value=fake_res),
            patch.object(youtube_yt, "_read_transcript_url", side_effect=fake_429),
            youtube_yt._youtube_block_scope() as outer_yt_block,
        ):
            out = podcasts.search_podcasts("Apple", "2026-11-06", "2026-12-06", today=_dt.date(2026, 12, 6))
            assert outer_yt_block.tripped is False

        assert calls == 1  # second video short-circuited after first 429
        assert len(out["items"]) == 2  # degraded cleanly to chapters
        assert out["meta"]["partial_vtt"] is True

        # Next run starts fresh (ContextVar fast-fail did NOT leak globally) and 403 is per-video.
        podcasts.reset_search_cache()
        calls_403 = 0

        def fake_403_then_ok(req, timeout):
            nonlocal calls_403
            calls_403 += 1
            if calls_403 == 1:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
            return SAMPLE_VTT

        with (
            patch.object(podcasts, "_VTT_FETCH_SLOTS", threading.Semaphore(1)),
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", return_value=fake_res),
            patch.object(youtube_yt, "_read_transcript_url", side_effect=fake_403_then_ok),
        ):
            out2 = podcasts.search_podcasts("Apple", "2026-11-06", "2026-12-06", today=_dt.date(2026, 12, 6))
            assert calls_403 == 2
            assert out2["meta"]["partial_vtt"] is True
            assert out2["meta"]["vtt_failed"] == 1
            recovered = podcasts.search_podcasts("Apple", "2026-11-06", "2026-12-06", today=_dt.date(2026, 12, 6))
            assert calls_403 == 4
            assert recovered["meta"]["partial_vtt"] is False
        assert any(i["has_transcript"] for i in out2["items"])

    def test_isolated_block_scope_does_not_trip_outer_youtube_block(self):
        bot_err = subproc.SubprocResult(
            returncode=1,
            stdout="",
            stderr="ERROR: Sign in to confirm you're not a bot",
        )
        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", return_value=bot_err),
            youtube_yt._youtube_block_scope() as outer_yt_block,
        ):
            out = podcasts.search_podcasts("Apple", "2026-11-06", "2026-12-06", today=_dt.date(2026, 12, 6))
            assert outer_yt_block.tripped is False
        assert out["meta"]["blocked"] is True
        assert out["items"] == []

    def test_two_stage_channel_inspection_uses_flat_playlist_and_double_dash(self):
        search_empty = subproc.SubprocResult(returncode=0, stdout="", stderr="")
        flat_out = json.dumps({
            "id": "chanEp00001",
            "title": "Deep Dive on Apple Silicon",
            "duration": 4200,
        })
        flat_res = subproc.SubprocResult(returncode=0, stdout=flat_out, stderr="")
        meta_vid = _make_video(
            video_id="chanEp00001",
            title="Deep Dive on Apple Silicon",
            channel="Acquired",
            automatic_captions={},
        )
        meta_res = subproc.SubprocResult(returncode=0, stdout=json.dumps(meta_vid), stderr="")

        seen_cmds: List[List[str]] = []

        def fake_run(cmd, **kwargs):
            seen_cmds.append(cmd)
            if "--flat-playlist" in cmd:
                return flat_res
            if any("watch?v=chanEp00001" in arg for arg in cmd):
                return meta_res
            return search_empty

        with (
            patch.object(youtube_yt, "is_ytdlp_installed", return_value=True),
            patch.object(youtube_yt, "_run_ytdlp", side_effect=fake_run),
        ):
            out = podcasts.search_podcasts(
                "Apple",
                "2026-11-06",
                "2026-12-06",
                channels=["@AcquiredFM", "--evil"],
                today=_dt.date(2026, 12, 6),
            )
        assert [i["video_id"] for i in out["items"]] == ["chanEp00001"]
        flat_cmds = [c for c in seen_cmds if "--flat-playlist" in c]
        assert len(flat_cmds) == 1
        assert "--" in flat_cmds[0]
        assert flat_cmds[0][-1] == "https://www.youtube.com/@AcquiredFM/videos"



def test_ytdlp_search_passes_ignore_no_formats_error_and_marks_chapter_only_highlights(monkeypatch):
    captured_cmds: list[list[str]] = []
    video = {
        "id": "chaponly111",
        "title": "AI Agents Deep Dive",
        "channel": "Tech Pod",
        "channel_id": "UC1234567890123456789012",
        "upload_date": "20261201",
        "duration": 2400,
        "view_count": 15000,
        "like_count": 300,
        "chapters": [{"title": "Why OpenClaw", "start_time": 146, "end_time": 420}],
    }

    def fake_run(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        return subproc.SubprocResult(returncode=0, stdout=json.dumps(video) + "\n", stderr="")

    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: True)
    monkeypatch.setattr(youtube_yt, "_run_ytdlp", fake_run)
    res = podcasts.search_podcasts(
        "OpenClaw", "2026-11-06", "2026-12-06", depth="default"
    )
    assert res.get("error") is None
    assert captured_cmds
    assert "--ignore-errors" in captured_cmds[0]
    assert "--ignore-no-formats-error" in captured_cmds[0]
    items = res["items"]
    assert len(items) == 1
    hls = items[0]["timestamped_highlights"]
    assert len(hls) == 1
    assert hls[0]["chapter_only"] is True



def test_platform_boilerplate_substring_and_description_only_guards():
    # Platform promo boilerplate must not match company topics like Apple or Spotify.
    apple_terms = podcasts._extract_topic_terms("Apple")
    assert podcasts._text_matches_topic("Listen on Apple Podcasts and Spotify", "Apple", apple_terms) is False
    assert podcasts._text_matches_topic("pineapple farming tips", "Apple", apple_terms) is False
    assert podcasts._text_matches_topic("Apple Silicon M5 architecture review", "Apple", apple_terms) is True

    # Topic explicitly naming Apple Podcasts still matches.
    ap_terms = podcasts._extract_topic_terms("Apple Podcasts")
    assert podcasts._text_matches_topic("Apple Podcasts launches transcripts", "Apple Podcasts", ap_terms) is True

    # Description-only match with no chapters and no VTT cues must NOT admit episode.
    hls, passes, _ = podcasts.extract_podcast_highlights(
        video_id="bakery12345",
        title="How I built a bakery business",
        description="Subscribe on Apple Podcasts and Spotify",
        duration=2400,
        chapters=[],
        cues=[],
        topic="Apple",
    )
    assert passes is False
    assert hls == []

    # Title-only match with intro greeting cues passes relevance WITHOUT quoting the intro.
    intro_cues = [
        (2, "Welcome back to the show everybody, thanks for tuning in today."),
        (8, "Make sure to like and subscribe before we get into today's episode."),
        (14, "We have an awesome guest joining us in the studio right now."),
    ]
    hls2, passes2, _ = podcasts.extract_podcast_highlights(
        video_id="titleonly11",
        title="Apple Q4 Earnings Deep Dive",
        description="",
        duration=2400,
        chapters=[],
        cues=intro_cues,
        topic="Apple",
    )
    assert passes2 is True
    assert hls2 == []


def test_vevo_suffix_brand_media_and_dot_only_channel_rejection():
    assert podcasts._is_brand_media_noise("TaylorSwiftVEVO", "", "Taylor Swift") is True
    assert podcasts._is_brand_media_noise("TaylorSwiftVEVO", "", "VEVO documentary") is False
    assert podcasts.validate_podcast_channel("@..") is None
    assert podcasts.validate_podcast_channel("..") is None
    assert podcasts.validate_podcast_channel("@---") is None
    assert podcasts.validate_podcast_channel("@AcquiredFM") == "@AcquiredFM"


def test_vtt_parallel_worker_catches_unexpected_errors_and_counts_failures(monkeypatch):
    def boom(_url, *, timeout):
        raise RuntimeError("unexpected parser crash")

    monkeypatch.setattr(podcasts, "_fetch_vtt_direct", boom)
    res, attempted, failed = podcasts._fetch_vtts_parallel(
        [{"video_id": "crash123456", "_vtt_url": "https://www.youtube.com/api/timedtext?v=crash123456&fmt=vtt"}],
        vtt_limit=2,
    )
    assert res == {}
    assert attempted == 1
    assert failed == 1



def test_chapter_without_captions_in_range_never_quotes_opening_intro():
    cues = [
        (5, "Welcome back everyone, today we are starting with studio announcements."),
        (12, "Before we begin, check out our newsletter and live tour dates."),
    ]
    chapters = [
        {"title": "Intro", "start_seconds": 0, "end_seconds": 60},
        {"title": "Apple Silicon Deep Dive", "start_seconds": 1200, "end_seconds": 1800},
    ]
    hls, passes, _ = podcasts.extract_podcast_highlights(
        video_id="chapgap1111",
        title="Weekly Tech Show",
        description="",
        duration=2400,
        chapters=chapters,
        cues=cues,
        topic="Apple Silicon",
    )
    assert passes is True
    assert len(hls) == 1
    assert hls[0].get("chapter_only") is True
    assert "studio announcements" not in hls[0]["text"]
    assert hls[0]["start_seconds"] == 1200


def test_sponsor_chapters_and_adjacent_sponsor_cues_never_become_evidence():
    # Sponsor chapter must not admit an otherwise off-topic episode.
    sponsor_cues = [
        (600, "This episode is brought to you by Stripe. Use promo code POD20 for 20 percent off."),
        (615, "Stripe makes billing easy for modern startups."),
    ]
    hls, passes, _ = podcasts.extract_podcast_highlights(
        video_id="spons111111",
        title="Gardening Tips Weekly",
        description="",
        duration=2400,
        chapters=[{"title": "Stripe sponsor", "start_seconds": 600, "end_seconds": 660}],
        cues=sponsor_cues,
        topic="Stripe",
    )
    assert passes is False
    assert hls == []

    # Adjacent sponsor cue after valid topic mentions must be filtered out of the joined excerpt.
    mixed_cues = [
        (200, "Stripe just shipped its new usage billing API for AI agents."),
        (210, "Teams migrating to Stripe billing cut metering code in half."),
        (255, "This episode is brought to you by AcmeVPN, use promo code SAVE50 today."),
    ]
    hls2, passes2, _ = podcasts.extract_podcast_highlights(
        video_id="spons222222",
        title="Payments Engineering",
        description="",
        duration=2400,
        chapters=[],
        cues=mixed_cues,
        topic="Stripe",
    )
    assert passes2 is True
    assert hls2
    assert "AcmeVPN" not in hls2[0]["text"]
    assert "SAVE50" not in hls2[0]["text"]

    # Real advertising discussion chapter ("Meta ads revenue") must NOT be dropped as a sponsor break.
    hls3, passes3, _ = podcasts.extract_podcast_highlights(
        video_id="metaads1111",
        title="Q4 Earnings Roundtable",
        description="",
        duration=2400,
        chapters=[{"title": "Meta ads revenue", "start_seconds": 900, "end_seconds": 1200}],
        cues=[],
        topic="Meta",
    )
    assert passes3 is True
    assert len(hls3) == 1
    assert hls3[0]["chapter"] == "Meta ads revenue"
