"""Tests for YouTube transcript highlights and yt-dlp safety flags."""

import json
import os
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from lib import youtube_yt


def _write_transcript_fixture(directory):
    (Path(directory) / "abc123.en.vtt").write_text(
        "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nOffline transcript fixture.\n",
        encoding="utf-8",
    )


class _DummyProc:
    def __init__(self):
        self.pid = 12345
        self.returncode = 0

    def communicate(self, timeout=None):
        return "", ""

    def wait(self, timeout=None):
        return 0


class TestYouTubeEngagementZero(unittest.TestCase):
    """Verify that 0 engagement counts are preserved (not coerced to fallback)."""

    def test_zero_view_count_preserved(self):
        """video.get('view_count') == 0 must stay 0, not become the fallback."""
        from lib.subproc import SubprocResult

        youtube_yt.reset_search_cache()
        self.addCleanup(youtube_yt.reset_search_cache)
        video = {
            "id": "abc123",
            "title": "Test",
            "view_count": 0,
            "like_count": 0,
            "comment_count": 0,
            "upload_date": "20260301",
            "description": "desc",
        }
        positive = dict(video, id="positive", view_count=321, like_count=7, comment_count=2)
        result = SubprocResult(
            returncode=0,
            stdout="\n".join(json.dumps(item) for item in (video, positive)),
            stderr="",
        )
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=result):
            out = youtube_yt.search_youtube("Test", "2026-02-01", "2026-03-01")

        self.assertNotIn("error", out)
        self.assertEqual([item["video_id"] for item in out["items"]], ["positive", "abc123"])
        self.assertEqual(out["items"][0]["engagement"], {"views": 321, "likes": 7, "comments": 2})
        self.assertEqual(out["items"][1]["engagement"], {"views": 0, "likes": 0, "comments": 0})


class TestYtDlpFlags(unittest.TestCase):
    def setUp(self):
        youtube_yt.reset_search_cache()

    def _fake_result(self, stdout: str = "", returncode: int = 0):
        from lib.subproc import SubprocResult
        return SubprocResult(returncode=returncode, stdout=stdout, stderr="")

    def test_search_ignores_global_config_and_browser_cookies(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()) as run_mock:
            youtube_yt.search_youtube("Claude Code", "2026-02-01", "2026-03-01")

        cmd = run_mock.call_args.args[0]
        self.assertIn("--ignore-config", cmd)
        self.assertIn("--no-cookies-from-browser", cmd)

    def test_transcript_fetch_ignores_global_config_and_browser_cookies(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
             mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()) as run_mock:
            _write_transcript_fixture(temp_dir)
            transcript = youtube_yt.fetch_transcript("abc123", temp_dir)

        self.assertEqual(transcript, "Offline transcript fixture.")
        cmd = run_mock.call_args.args[0]
        self.assertIn("--ignore-config", cmd)
        self.assertIn("--no-cookies-from-browser", cmd)


class TestYtDlpSubLangs(unittest.TestCase):
    """Verify LAST30DAYS_YT_SUB_LANGS knob and language-agnostic VTT matching."""

    def _fake_result(self, stdout: str = "", returncode: int = 0):
        from lib.subproc import SubprocResult
        return SubprocResult(returncode=returncode, stdout=stdout, stderr="")

    def test_default_sub_langs_when_env_unset(self):
        """When LAST30DAYS_YT_SUB_LANGS is not set, the default is en,es,pt."""
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LAST30DAYS_YT_SUB_LANGS", None)
            self.assertEqual(youtube_yt._ytdlp_sub_langs(), "en,es,pt")

    def test_env_var_overrides_default(self):
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "fr,de"}):
            self.assertEqual(youtube_yt._ytdlp_sub_langs(), "fr,de")

    def test_env_var_normalizes_whitespace_and_case(self):
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": " EN , Es , PT "}):
            self.assertEqual(youtube_yt._ytdlp_sub_langs(), "en,es,pt")

    def test_env_var_handles_empty_segments(self):
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "en,,pt,"}):
            self.assertEqual(youtube_yt._ytdlp_sub_langs(), "en,pt")

    def test_env_var_empty_string_falls_back_to_default(self):
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "   "}):
            self.assertEqual(youtube_yt._ytdlp_sub_langs(), "en,es,pt")

    def test_transcript_cmd_uses_default_sub_langs(self):
        """Regression: the --sub-lang arg covers en,es,pt by default (issue #469).

        Each language is requested original-speech first (#1314).
        """
        with tempfile.TemporaryDirectory() as temp_dir, \
             mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()) as run_mock:
            os.environ.pop("LAST30DAYS_YT_SUB_LANGS", None)
            _write_transcript_fixture(temp_dir)
            transcript = youtube_yt.fetch_transcript("abc123", temp_dir)

        self.assertEqual(transcript, "Offline transcript fixture.")
        cmd = run_mock.call_args_list[0].args[0]
        idx = cmd.index("--sub-lang")
        self.assertEqual(cmd[idx + 1], "en-orig,es-orig,pt-orig,en,es,pt")

    def test_transcript_cmd_respects_env_var_override(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
             mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "fr,de,it"}), \
             mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()) as run_mock:
            _write_transcript_fixture(temp_dir)
            transcript = youtube_yt.fetch_transcript("abc123", temp_dir)

        self.assertEqual(transcript, "Offline transcript fixture.")
        cmd = run_mock.call_args_list[0].args[0]
        idx = cmd.index("--sub-lang")
        self.assertEqual(cmd[idx + 1], "fr-orig,de-orig,it-orig,fr,de,it")

    def test_transcript_cmd_requests_uploaded_and_auto_subtitles(self):
        """#1313: manual-only subtitles must not exit 0 with no file."""
        with tempfile.TemporaryDirectory() as temp_dir, \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()) as run_mock:
            _write_transcript_fixture(temp_dir)
            youtube_yt._fetch_transcript_ytdlp("abc123", temp_dir)

        cmd = run_mock.call_args_list[0].args[0]
        self.assertIn("--write-subs", cmd)
        self.assertIn("--write-auto-subs", cmd)

    def test_ssh_transcript_cmd_requests_uploaded_subs_and_orig_first(self):
        from lib.subproc import SubprocResult
        result = SubprocResult(returncode=0, stdout="WEBVTT\n", stderr="")
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "en"}), \
             mock.patch.object(youtube_yt, "_run_ytdlp", return_value=result) as run_mock:
            youtube_yt._fetch_transcript_ytdlp_via_ssh("abc123", "macmini")

        remote_script = run_mock.call_args.args[0][-1]
        self.assertIn("--write-subs --write-auto-subs --sub-lang en-orig,en ", remote_script)

    def test_request_langs_do_not_double_explicit_orig(self):
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "fr,en-orig,en"}):
            self.assertEqual(youtube_yt._ytdlp_request_langs(), "fr-orig,en-orig,fr,en")

    def test_vtt_matching_prefers_plain_track_within_a_language(self):
        """A plain track that downloaded may be the uploaded subtitle; keep it."""
        with tempfile.TemporaryDirectory() as temp_dir:
            for name in ("abc123.en.vtt", "abc123.en-orig.vtt", "abc123.es-orig.vtt"):
                (Path(temp_dir) / name).write_text("WEBVTT\n")
            picked = youtube_yt._pick_ytdlp_vtt("abc123", temp_dir, ["en", "es", "pt"])
        self.assertEqual(picked.name, "abc123.en.vtt")

    def test_vtt_matching_falls_back_to_orig_track(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            for name in ("abc123.en-orig.vtt", "abc123.es.vtt"):
                (Path(temp_dir) / name).write_text("WEBVTT\n")
            picked = youtube_yt._pick_ytdlp_vtt("abc123", temp_dir, ["en", "es", "pt"])
        self.assertEqual(picked.name, "abc123.en-orig.vtt")

    def test_configured_orig_code_keeps_its_language_priority(self):
        """`en-orig` in SUB_LANGS ranks English first, not after every listed code."""
        with tempfile.TemporaryDirectory() as temp_dir:
            for name in ("abc123.fr.vtt", "abc123.en-orig.vtt"):
                (Path(temp_dir) / name).write_text("WEBVTT\n")
            picked = youtube_yt._pick_ytdlp_vtt("abc123", temp_dir, ["en-orig", "fr"])
        self.assertEqual(picked.name, "abc123.en-orig.vtt")

    def test_dubbed_video_keeps_orig_track_after_plain_track_429(self):
        """#1314: `en` 429s after `en-orig` downloaded; keep it, no retry, no SC."""
        from lib.subproc import SubprocResult
        failed = SubprocResult(
            returncode=1, stdout="",
            stderr="ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            def _run(cmd, timeout, **_kwargs):
                (Path(temp_dir) / "dub123.en-orig.vtt").write_text(
                    "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nOriginal speech captions.\n",
                )
                return failed

            with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": ""}), \
                 mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(youtube_yt, "_ytdlp_ssh_host", return_value=None), \
                 mock.patch.object(youtube_yt, "_run_ytdlp", side_effect=_run) as run_mock, \
                 mock.patch.object(youtube_yt, "_sc_fetch_transcript") as sc_mock:
                transcript = youtube_yt.fetch_transcript("dub123", temp_dir, token="dummy-key")

        self.assertEqual(transcript, "Original speech captions.")
        self.assertEqual(run_mock.call_count, 1)
        sc_mock.assert_not_called()

    def test_vtt_matching_picks_non_english_track(self):
        """When yt-dlp writes a Spanish track (no English available), we read it."""
        with tempfile.TemporaryDirectory() as temp_dir:
            # Simulate yt-dlp output: only a Spanish VTT is available
            (Path(temp_dir) / "abc123.es.vtt").write_text(
                "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHola mundo esta es una prueba.\n",
                encoding="utf-8",
            )
            with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()):
                vtt = youtube_yt._fetch_transcript_ytdlp("abc123", temp_dir)

        self.assertIsNotNone(vtt)
        self.assertIn("Hola mundo", vtt)

    def test_partial_success_returns_vtt_despite_nonzero_exit(self):
        """A non-zero yt-dlp exit must not discard a VTT already on disk.

        Regression for the 0/N-transcripts bug: with the default
        ``--sub-lang en,es,pt``, an English video fetches ``en`` successfully,
        then ``es``/``pt`` hit a 429 and yt-dlp exits non-zero. The ``en``
        track is already written and must be returned, not discarded (and not
        retried back into the same rate limit).
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "abc123.en.vtt").write_text(
                "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nThis is the english transcript.\n",
                encoding="utf-8",
            )
            status: dict = {}
            with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(
                     youtube_yt.subproc,
                     "run_with_timeout",
                     return_value=self._fake_result(returncode=1),
                 ) as run_mock:
                vtt = youtube_yt._fetch_transcript_ytdlp("abc123", temp_dir, status)

        self.assertIsNotNone(vtt)
        self.assertIn("english transcript", vtt)
        self.assertNotIn("ytdlp_error", status)
        # Salvage must short-circuit the retry loop: yt-dlp must not be called a
        # second time when a partial VTT is already on disk (locks in the
        # no-retry guarantee against a future salvage-after-retry regression).
        self.assertEqual(run_mock.call_count, 1)

    def test_vtt_matching_respects_non_default_priority(self):
        """When multiple tracks exist, the user-requested priority wins
        over alphabetical order (regression for the Greptile review on #486)."""
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "abc123.en.vtt").write_text(
                "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nEnglish first track.\n",
                encoding="utf-8",
            )
            (Path(temp_dir) / "abc123.es.vtt").write_text(
                "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nSpanish second track.\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "es,en"}), \
                 mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()):
                vtt = youtube_yt._fetch_transcript_ytdlp("abc123", temp_dir)

        self.assertIsNotNone(vtt)
        self.assertIn("Spanish", vtt)

    def test_vtt_matching_unknown_suffix_sorts_last(self):
        """A non-lang suffix (e.g. a stray .tmp or .live_chat) must not
        win over a real track that just happens to be alphabetically later."""
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "abc123.zz.vtt").write_text(
                "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nZZ track content.\n",
                encoding="utf-8",
            )
            (Path(temp_dir) / "abc123.es.vtt").write_text(
                "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nSpanish content.\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "es,en,pt"}), \
                 mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=self._fake_result()):
                vtt = youtube_yt._fetch_transcript_ytdlp("abc123", temp_dir)

        self.assertIsNotNone(vtt)
        self.assertIn("Spanish", vtt)


class TestExtractTranscriptHighlights(unittest.TestCase):
    def test_extracts_specific_sentences(self):
        transcript = (
            "Hey guys welcome back to the channel. "
            "In today's video we're looking at something special. "
            "The Lego Bugatti Chiron took 13,438 hours to build with over 1 million pieces. "
            "Don't forget to subscribe and hit the bell. "
            "The tolerance on each brick is 0.002 millimeters which is insane for injection molding. "
            "So yeah that's pretty cool. "
            "Thanks for watching see you next time."
        )
        highlights = youtube_yt.extract_transcript_highlights(transcript, "Lego")
        self.assertTrue(len(highlights) > 0)
        joined = " ".join(highlights)
        self.assertIn("13,438", joined)
        self.assertNotIn("subscribe", joined)
        self.assertNotIn("welcome back", joined)

    def test_empty_transcript(self):
        self.assertEqual(youtube_yt.extract_transcript_highlights("", "test"), [])

    def test_respects_limit(self):
        sentences = ". ".join(
            f"The model {i} has {i * 100} parameters and runs at {i * 10} tokens per second"
            for i in range(20)
        ) + "."
        highlights = youtube_yt.extract_transcript_highlights(sentences, "model", limit=3)
        self.assertEqual(len(highlights), 3)

    def test_punctuation_free_transcript_produces_highlights(self):
        # Auto-generated YouTube captions often lack sentence-ending punctuation
        words = (
            "the new Tesla Model Y has 350 miles of range and costs about 45000 dollars "
            "which makes it one of the most affordable electric vehicles on the market today "
            "compared to the BMW iX which starts at 87000 the value proposition is pretty clear "
            "and with the 7500 dollar tax credit you can get it for under 40000"
        )
        highlights = youtube_yt.extract_transcript_highlights(words, "Tesla Model Y")
        self.assertTrue(len(highlights) > 0, "Should produce highlights from punctuation-free text")


class TestFetchTranscriptDirect(unittest.TestCase):
    """Tests for _fetch_transcript_direct() — direct HTTP transcript fetching."""

    # Minimal ytInitialPlayerResponse JSON with a caption track
    _PLAYER_RESPONSE = json.dumps({
        "captions": {
            "playerCaptionsTracklistRenderer": {
                "captionTracks": [
                    {
                        "baseUrl": "https://www.youtube.com/api/timedtext?v=abc123&lang=en",
                        "languageCode": "en",
                    }
                ]
            }
        }
    })

    _WATCH_HTML = (
        '<html><script>var ytInitialPlayerResponse = '
        + _PLAYER_RESPONSE
        + ';</script></html>'
    )

    _SAMPLE_VTT = (
        "WEBVTT\n\n"
        "00:00:00.000 --> 00:00:02.000\n"
        "Hello world this is a test sentence with enough words to pass.\n\n"
        "00:00:02.000 --> 00:00:04.000\n"
        "Another line of transcript text here for testing purposes.\n"
    )

    def _mock_urlopen(self, url_or_req, *, timeout=None):
        """Return watch HTML or VTT depending on URL."""
        url = url_or_req.full_url if hasattr(url_or_req, 'full_url') else url_or_req

        class _Resp:
            def __init__(self, data):
                self._data = data.encode("utf-8")
            def read(self):
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        if "watch?" in url:
            return _Resp(self._WATCH_HTML)
        elif "timedtext" in url:
            return _Resp(self._SAMPLE_VTT)
        raise urllib.error.URLError("unexpected URL")

    def test_extracts_vtt_from_mock_page(self):
        """Happy path: extracts VTT text from a page with captions."""
        with mock.patch("lib.youtube_yt.urllib.request.urlopen", side_effect=self._mock_urlopen):
            result = youtube_yt._fetch_transcript_direct("abc123")
        self.assertIsNotNone(result)
        self.assertIn("WEBVTT", result)
        self.assertIn("Hello world", result)

    def test_no_captions_returns_none(self):
        """Video with no caption tracks returns None."""
        no_captions_response = json.dumps({"captions": {"playerCaptionsTracklistRenderer": {"captionTracks": []}}})
        html = f'<html><script>var ytInitialPlayerResponse = {no_captions_response};</script></html>'

        class _Resp:
            def __init__(self, data):
                self._data = data.encode("utf-8")
            def read(self):
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        def mock_open(req, *, timeout=None):
            return _Resp(html)

        with mock.patch("lib.youtube_yt.urllib.request.urlopen", side_effect=mock_open):
            result = youtube_yt._fetch_transcript_direct("nocaps")
        self.assertIsNone(result)

    def test_http_timeout_returns_none(self):
        """HTTP timeout on watch page returns None."""
        def timeout_open(req, *, timeout=None):
            raise TimeoutError("timed out")

        with mock.patch("lib.youtube_yt.urllib.request.urlopen", side_effect=timeout_open):
            result = youtube_yt._fetch_transcript_direct("timeout_vid")
        self.assertIsNone(result)

    def test_direct_vtt_feeds_into_clean_vtt(self):
        """VTT from direct fetch produces clean plaintext via _clean_vtt()."""
        cleaned = youtube_yt._clean_vtt(self._SAMPLE_VTT)
        self.assertNotIn("WEBVTT", cleaned)
        self.assertNotIn("-->", cleaned)
        self.assertIn("Hello world", cleaned)
        self.assertIn("Another line", cleaned)


class TestFetchTranscriptFallback(unittest.TestCase):
    """Tests that fetch_transcript picks yt-dlp or direct path correctly."""

    def test_uses_ytdlp_when_installed(self):
        """When yt-dlp is installed, uses _fetch_transcript_ytdlp."""
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp", return_value="WEBVTT\n\nfake") as yt_mock, \
             mock.patch.object(youtube_yt, "_fetch_transcript_direct") as direct_mock:
            result = youtube_yt.fetch_transcript("vid1", "/tmp/test")
        yt_mock.assert_called_once_with("vid1", "/tmp/test", status=None, fast_fail=False)
        direct_mock.assert_not_called()

    def test_uses_direct_when_ytdlp_missing(self):
        """When yt-dlp is NOT installed, falls back to _fetch_transcript_direct."""
        sample_vtt = (
            "WEBVTT\n\n"
            "00:00:00.000 --> 00:00:02.000\n"
            "Direct transcript content with enough words for testing.\n"
        )
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=False), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp") as yt_mock, \
             mock.patch.object(youtube_yt, "_fetch_transcript_direct", return_value=sample_vtt) as direct_mock:
            result = youtube_yt.fetch_transcript("vid2", "/tmp/test")
        yt_mock.assert_not_called()
        direct_mock.assert_called_once_with("vid2", status=None)
        self.assertIsNotNone(result)
        self.assertIn("Direct transcript content", result)

    def test_returns_none_when_both_fail(self):
        """Returns None when the chosen path returns None."""
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=False), \
             mock.patch.object(youtube_yt, "_fetch_transcript_direct", return_value=None):
            result = youtube_yt.fetch_transcript("novid", "/tmp/test")
        self.assertIsNone(result)


class TestExpandYouTubeQueries(unittest.TestCase):
    """Tests for expand_youtube_queries() multi-query generation."""

    def test_default_depth_returns_two_plus_queries(self):
        queries = youtube_yt.expand_youtube_queries("Kanye West", "default")
        self.assertGreaterEqual(len(queries), 2)
        # First query is the core subject
        self.assertEqual(queries[0].lower(), "kanye west")

    def test_how_to_intent_includes_tutorial_variant(self):
        # Use deep depth so the intent variant isn't capped out by core + original
        queries = youtube_yt.expand_youtube_queries("how to use Docker", "deep")
        variant_found = any(
            "tutorial" in q.lower() or "guide" in q.lower() or "explained" in q.lower()
            for q in queries
        )
        self.assertTrue(
            variant_found,
            f"Expected tutorial/guide/explained in queries: {queries}",
        )

    def test_product_intent_includes_review_variant(self):
        # Use deep depth so the intent variant isn't capped out
        queries = youtube_yt.expand_youtube_queries("best running shoes", "deep")
        variant_found = any("review" in q.lower() for q in queries)
        self.assertTrue(variant_found, f"Expected 'review' in queries: {queries}")

    def test_comparison_intent_includes_vs_variant(self):
        queries = youtube_yt.expand_youtube_queries("Claude vs Gemini", "default")
        variant_found = any("vs" in q.lower() or "compared" in q.lower() for q in queries)
        self.assertTrue(variant_found, f"Expected 'vs' or 'compared' in queries: {queries}")

    def test_quick_depth_returns_one_query(self):
        queries = youtube_yt.expand_youtube_queries("Kanye West", "quick")
        self.assertEqual(len(queries), 1)

    def test_deep_depth_returns_three_queries(self):
        queries = youtube_yt.expand_youtube_queries("Kanye West", "deep")
        self.assertEqual(len(queries), 3)

    def test_single_word_returns_at_least_one(self):
        queries = youtube_yt.expand_youtube_queries("React", "default")
        self.assertGreaterEqual(len(queries), 1)

    def test_temporal_words_stripped_from_core(self):
        queries = youtube_yt.expand_youtube_queries("kanye west last 30 days", "default")
        core = queries[0].lower()
        self.assertNotIn("last", core)
        self.assertNotIn("days", core)
        self.assertIn("kanye", core)
        self.assertIn("west", core)


class TestTranscriptCandidateSortKey(unittest.TestCase):
    """Tests for _transcript_candidate_sort_key recency-boosted ordering."""

    @staticmethod
    def _d(days_ago: int) -> str:
        return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d")

    def _make_item(self, video_id, views, date_str):
        return {
            "video_id": video_id,
            "title": f"Video {video_id}",
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "channel_name": "TestChannel",
            "date": date_str,
            "engagement": {"views": views, "likes": 10, "comments": 5},
            "relevance": 0.8,
            "why_relevant": "test",
            "description": "test desc",
            "duration": 600,
        }

    def test_recency_breaks_views_tie(self):
        """When views are equal, the more recent video gets a higher sort key."""
        new = self._make_item("new", 100_000, self._d(1))
        old = self._make_item("old", 100_000, self._d(13))
        self.assertGreater(
            youtube_yt._transcript_candidate_sort_key(new),
            youtube_yt._transcript_candidate_sort_key(old),
        )

    def test_old_high_view_can_still_qualify_for_transcript(self):
        """An old video with very high views still gets a transcript slot;
        recency is a tiebreaker, not a gate."""
        old_high = self._make_item("old_high", 10_000_000, self._d(45))
        recent_low = self._make_item("recent_low", 100, self._d(1))
        self.assertGreater(
            youtube_yt._transcript_candidate_sort_key(old_high),
            youtube_yt._transcript_candidate_sort_key(recent_low),
        )

    def test_no_date_falls_to_back(self):
        """An item with no date gets recency 0, sorting behind dated items."""
        no_date = self._make_item("no_date", 50_000, "")
        dated = self._make_item("dated", 50_000, self._d(5))
        self.assertGreater(
            youtube_yt._transcript_candidate_sort_key(dated),
            youtube_yt._transcript_candidate_sort_key(no_date),
        )

    def test_transcript_candidates_pick_recent_over_old_same_views(self):
        """search_and_transcribe selects candidates by (views, recency),
        so a recent video is tried before an equal-view older video."""
        items = [
            self._make_item("old", 100_000, self._d(13)),
            self._make_item("recent", 100_000, self._d(1)),
            self._make_item("mid", 50_000, self._d(5)),
        ]

        def fake_search(*args, **kwargs):
            return {"items": items}

        call_args_list = []

        def fake_fetch(video_ids, max_workers=5, out_captions_disabled=None, token=None, **_kwargs):
            call_args_list.extend(video_ids)
            return {vid: "transcript" for vid in video_ids}

        with mock.patch.object(youtube_yt, "search_youtube", side_effect=fake_search), \
             mock.patch.object(youtube_yt, "fetch_transcripts_parallel", side_effect=fake_fetch):
            youtube_yt.search_and_transcribe("test", self._d(14), self._d(0), depth="default")

        # transcript_limit=2, attempt_count=4 (limited to 3 items)
        # Sorted by (views, recency): recent(100k) > old(100k) > mid(50k)
        self.assertEqual(call_args_list[:2], ["recent", "old"],
                         "Recent video should be tried before equal-view older video")


class TestSearchAndTranscribe(unittest.TestCase):
    """Tests for search_and_transcribe() end-to-end flow."""

    def _make_item(self, video_id, views):
        return {
            "video_id": video_id,
            "title": f"Video {video_id}",
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "channel_name": "TestChannel",
            "date": "2026-03-15",
            "engagement": {"views": views, "likes": 10, "comments": 5},
            "relevance": 0.8,
            "why_relevant": "test",
            "description": "test desc",
            "duration": 600,
        }

    def test_transcripts_attached_when_top_videos_lack_captions(self):
        """When top-viewed videos have no captions, lower-ranked ones still get transcripts."""
        items = [
            self._make_item("music1", 1_000_000),   # no captions (music video)
            self._make_item("music2", 500_000),      # no captions (music video)
            self._make_item("talk1", 50_000),         # has captions
            self._make_item("talk2", 25_000),         # has captions
        ]

        # fetch_transcripts_parallel returns None for music videos, text for talks
        def fake_parallel(video_ids, max_workers=5, out_captions_disabled=None, token=None, **_kwargs):
            result = {}
            for vid in video_ids:
                if vid.startswith("talk"):
                    result[vid] = "This is a detailed discussion about the topic with 100 data points."
                else:
                    result[vid] = None
            return result

        with mock.patch.object(youtube_yt, "search_youtube", return_value={"items": items}), \
             mock.patch.object(youtube_yt, "fetch_transcripts_parallel", side_effect=fake_parallel) as ft_mock:
            result = youtube_yt.search_and_transcribe("test topic", "2026-03-01", "2026-03-31", depth="default")

        # Should have attempted more than just the top 2 (transcript_limit=2)
        called_ids = ft_mock.call_args[0][0]
        self.assertGreater(len(called_ids), 2, "Should attempt more than transcript_limit candidates")
        self.assertIn("talk1", called_ids)
        self.assertIn("talk2", called_ids)

        # talk1 and talk2 should have transcripts
        items_by_id = {i["video_id"]: i for i in result["items"]}
        self.assertTrue(items_by_id["talk1"]["transcript_snippet"])
        self.assertTrue(items_by_id["talk1"]["transcript_highlights"])
        # music videos should have empty transcripts
        self.assertFalse(items_by_id["music1"]["transcript_snippet"])

    def test_transcript_limit_zero_skips_fetch(self):
        """When transcript_limit is 0 (quick depth), no transcripts are fetched."""
        youtube_yt.reset_transcript_fetch_stats()
        items = [self._make_item("vid1", 1000)]
        with mock.patch.object(youtube_yt, "search_youtube", return_value={"items": items}), \
             mock.patch.object(youtube_yt, "fetch_transcripts_parallel") as ft_mock:
            result = youtube_yt.search_and_transcribe("test", "2026-03-01", "2026-03-31", depth="quick")

        ft_mock.assert_not_called()
        self.assertEqual(result["items"][0]["transcript_snippet"], "")
        self.assertEqual(youtube_yt.get_transcript_fetch_stats()["skipped"], 1)

    def test_no_items_returns_early(self):
        """When search returns no items, returns without fetching transcripts."""
        with mock.patch.object(youtube_yt, "search_youtube", return_value={"items": []}), \
             mock.patch.object(youtube_yt, "fetch_transcripts_parallel") as ft_mock:
            result = youtube_yt.search_and_transcribe("nothing", "2026-03-01", "2026-03-31")

        ft_mock.assert_not_called()


class TestTranscriptFetchStats(unittest.TestCase):
    """Track yt-dlp fetch outcomes for quality_nudge (#531 false stale-yt-dlp nudge)."""

    FROM_DATE = "2026-03-01"
    TO_DATE = "2026-03-31"

    def setUp(self):
        youtube_yt.reset_transcript_fetch_stats()

    def _make_item(self, video_id, views, date):
        return {
            "video_id": video_id,
            "title": f"Video {video_id}",
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "channel_name": "TestChannel",
            "date": date,
            "engagement": {"views": views, "likes": 10, "comments": 5},
            "relevance": 0.8,
            "why_relevant": "test",
            "description": "test desc",
            "duration": 600,
        }

    def _run(self, items, fake_parallel=None):
        if fake_parallel is None:
            def fake_parallel(video_ids, max_workers=5, out_captions_disabled=None, token=None, **_kwargs):
                return {vid: "A detailed transcript about the topic." for vid in video_ids}
        with mock.patch.object(youtube_yt, "search_youtube", return_value={"items": items}), \
             mock.patch.object(youtube_yt, "fetch_transcripts_parallel", side_effect=fake_parallel):
            return youtube_yt.search_and_transcribe(
                "test topic", self.FROM_DATE, self.TO_DATE, depth="default",
            )

    def test_fetch_stats_track_attempts_and_failures(self):
        items = [
            self._make_item("ok1", 3_000, "2026-03-20"),
            self._make_item("fail1", 2_000, "2026-03-15"),
            self._make_item("nocap1", 1_000, "2026-03-10"),
        ]

        def fake_parallel(video_ids, max_workers=5, out_captions_disabled=None, token=None, **_kwargs):
            result = {}
            for vid in video_ids:
                if vid.startswith("nocap"):
                    result[vid] = None
                    if out_captions_disabled is not None:
                        out_captions_disabled.add(vid)
                elif vid.startswith("fail"):
                    result[vid] = None
                else:
                    result[vid] = "A detailed transcript about the topic."
            return result

        self._run(items, fake_parallel)

        stats = youtube_yt.get_transcript_fetch_stats()
        self.assertEqual(stats["attempts"], 3)
        # Captions-disabled videos can never succeed; they are not failures.
        self.assertEqual(stats["failures"], 1)

    def test_fetch_stats_zero_failures_when_all_succeed(self):
        # The #531 scenario: every fetch succeeds (on videos later pruned by
        # freshness scoring). failures must be 0 so quality_nudge does not
        # blame a stale yt-dlp binary.
        items = [self._make_item(f"v{i}", 1_000 * (i + 1), "2024-01-15") for i in range(4)]

        self._run(items)

        stats = youtube_yt.get_transcript_fetch_stats()
        self.assertEqual(stats["attempts"], 4)
        self.assertEqual(stats["failures"], 0)

    def test_fetch_stats_record_the_transcript_target_and_no_block(self):
        items = [self._make_item(f"v{i}", 1_000 * (i + 1), "2026-03-15") for i in range(8)]

        self._run(items)

        stats = youtube_yt.get_transcript_fetch_stats()
        self.assertEqual(stats["target"], youtube_yt.TRANSCRIPT_LIMITS["default"])
        self.assertEqual(stats["blocked"], 0)

    def test_fetch_stats_record_a_bot_check(self):
        items = [self._make_item(f"v{i}", 1_000 * (i + 1), "2026-03-15") for i in range(4)]

        def fake_parallel(video_ids, max_workers=5, out_captions_disabled=None, token=None, **_kwargs):
            youtube_yt._note_youtube_block("ERROR: Sign in to confirm you're not a bot")
            return {vid: None for vid in video_ids}

        self._run(items, fake_parallel)

        stats = youtube_yt.get_transcript_fetch_stats()
        self.assertEqual(stats["blocked"], 1)
        self.assertEqual(stats["failures"], stats["attempts"])

    def test_fetch_stats_count_scrapecreators_rescues(self):
        def fake_fetch(vid, temp_dir, status, token, rescue_budget=None):
            if vid == "rescued":
                status["sc_rescued"] = True
            return "A transcript."

        with mock.patch.object(youtube_yt, "fetch_transcript", side_effect=fake_fetch):
            youtube_yt.fetch_transcripts_parallel(["rescued", "plain"], token="sc-dummy")

        self.assertEqual(youtube_yt.get_transcript_fetch_stats()["sc_rescued"], 1)

    def test_quality_results_pass_the_new_stats_through(self):
        import last30days
        report = mock.Mock()
        report.items_by_source = {}
        report.source_status = {}
        report.errors_by_source = {}
        stats = {"attempts": 6, "failures": 4, "target": 2, "blocked": 1, "sc_rescued": 2}
        results = last30days._quality_research_results(report, {}, stats)
        self.assertEqual(results["youtube_transcript_target"], 2)
        self.assertEqual(results["youtube_transcript_skipped"], 0)
        self.assertEqual(results["youtube_bot_checked"], 1)
        self.assertEqual(results["youtube_sc_rescued"], 2)

    def test_sc_quick_depth_records_a_skip(self):
        raw = [{"id": "aaaaaaaaaaa", "title": "Quick", "viewCountInt": 3}]
        with mock.patch.object(youtube_yt, "_sc_youtube_search", return_value=raw), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript") as fetch:
            result = youtube_yt.search_youtube_sc(
                "topic", self.FROM_DATE, self.TO_DATE, depth="quick", token="k",
            )
        fetch.assert_not_called()
        stats = youtube_yt.get_transcript_fetch_stats()
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(stats["attempts"], 0)
        self.assertEqual(result["items"][0]["transcript_snippet"], "")

    def test_sc_default_depth_failed_transcripts_are_not_a_skip(self):
        raw = [{
            "id": "aaaaaaaaaaa", "title": "Default", "viewCountInt": 3,
            "date": "2026-03-15",
        }]
        with mock.patch.object(youtube_yt, "_sc_youtube_search", return_value=raw), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript", return_value=None) as fetch:
            result = youtube_yt.search_youtube_sc(
                "topic", self.FROM_DATE, self.TO_DATE, depth="default", token="k",
            )
        fetch.assert_called()
        stats = youtube_yt.get_transcript_fetch_stats()
        self.assertEqual(stats["skipped"], 0)
        self.assertEqual(stats["attempts"], 0)
        self.assertEqual(stats["target"], 0)
        self.assertEqual(result["items"][0]["transcript_snippet"], "")


class TestYtdlpSSHRouting(unittest.TestCase):
    """LAST30DAYS_YOUTUBE_SSH_HOST routes yt-dlp invocations through SSH for residential IP."""

    def setUp(self):
        # Ensure clean env for each test
        self._saved_env = os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)
        youtube_yt.reset_search_cache()

    def tearDown(self):
        os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)
        if self._saved_env is not None:
            os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = self._saved_env

    def test_no_env_var_returns_none(self):
        """Without the env var set, _ytdlp_ssh_host returns None."""
        self.assertIsNone(youtube_yt._ytdlp_ssh_host())

    def test_env_var_returns_host(self):
        """With LAST30DAYS_YOUTUBE_SSH_HOST set, _ytdlp_ssh_host returns it."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        self.assertEqual(youtube_yt._ytdlp_ssh_host(), "macmini")

    def test_env_var_whitespace_stripped(self):
        """Whitespace around the host alias is stripped."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "  macmini  "
        self.assertEqual(youtube_yt._ytdlp_ssh_host(), "macmini")

    def test_empty_env_var_falls_back_to_none(self):
        """An empty env var is treated as unset."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = ""
        self.assertIsNone(youtube_yt._ytdlp_ssh_host())

    def test_wrap_cmd_passthrough_when_unset(self):
        """wrap_ytdlp_cmd injects player_client but does not SSH-wrap when unset."""
        cmd = ["yt-dlp", "--ignore-config", "ytsearch5:test"]
        wrapped = youtube_yt.wrap_ytdlp_cmd(cmd)
        self.assertEqual(wrapped[0], "yt-dlp")
        self.assertIn("ytsearch5:test", wrapped)
        self.assertIn("--extractor-args", wrapped)
        self.assertIn("youtube:player_client=android", wrapped)

    def test_wrap_cmd_prepends_ssh_when_set(self):
        """wrap_ytdlp_cmd prepends ssh <host> when SSH routing is on."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        cmd = ["yt-dlp", "--ignore-config", "ytsearch5:test"]
        wrapped = youtube_yt.wrap_ytdlp_cmd(cmd)
        self.assertEqual(wrapped[0], "ssh")
        self.assertEqual(wrapped[1], "-o")
        self.assertEqual(wrapped[2], "BatchMode=yes")
        # `--` terminates SSH option parsing so a host starting with `-`
        # (e.g. `-oProxyCommand=...`) cannot be reinterpreted as a flag.
        self.assertEqual(wrapped[3], "--")
        self.assertEqual(wrapped[4], "macmini")
        # Final arg is the shell-quoted command string
        self.assertIn("yt-dlp", wrapped[5])
        self.assertIn("ytsearch5:test", wrapped[5])

    def test_wrap_cmd_quotes_args_with_spaces(self):
        """Args containing spaces or special chars are shell-quoted."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        cmd = ["yt-dlp", "ytsearch5:hello world", "--dump-json"]
        wrapped = youtube_yt.wrap_ytdlp_cmd(cmd)
        # shlex.quote wraps the whole arg in single quotes when it contains spaces
        self.assertIn("'ytsearch5:hello world'", wrapped[5])

    def test_wrap_cmd_uses_option_terminator(self):
        """`--` is inserted before host as defense-in-depth even for valid hosts."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        cmd = ["yt-dlp", "--version"]
        wrapped = youtube_yt.wrap_ytdlp_cmd(cmd)
        dash_idx = wrapped.index("--")
        self.assertEqual(wrapped[dash_idx + 1], "macmini")

    def test_host_alias_with_dash_prefix_is_rejected(self):
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "-p22"
        self.assertIsNone(youtube_yt._ytdlp_ssh_host())
        cmd = ["yt-dlp", "--version"]
        self.assertEqual(youtube_yt.wrap_ytdlp_cmd(cmd), cmd)

    def test_host_alias_with_option_payload_is_rejected(self):
        """Reject an SSH option payload independently of command option termination."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "-oProxyCommand=evil"
        self.assertIsNone(youtube_yt._ytdlp_ssh_host())
        # And the wrap function falls back to the local-execution path.
        cmd = ["yt-dlp", "--version"]
        self.assertEqual(youtube_yt.wrap_ytdlp_cmd(cmd), cmd)

    def test_host_alias_with_shell_metacharacters_is_rejected(self):
        """Host values containing spaces, semicolons, $, etc. are rejected."""
        for bad in ("host;rm -rf /", "host name", "host$IFS", "host`whoami`", "host&cmd"):
            os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = bad
            self.assertIsNone(
                youtube_yt._ytdlp_ssh_host(),
                msg=f"validator should reject {bad!r}",
            )

    def test_host_alias_validator_accepts_realistic_aliases(self):
        """Valid SSH config aliases are accepted: bare names, FQDNs, IPs."""
        for good in ("p22", "macmini", "home-server", "pi5.local", "192.168.1.10", "homelab_box"):
            os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = good
            self.assertEqual(youtube_yt._ytdlp_ssh_host(), good)

    def test_is_ytdlp_installed_short_circuits_with_ssh(self):
        """is_ytdlp_installed returns True without local check when SSH routing is on."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        with mock.patch("lib.youtube_yt.shutil.which", return_value=None) as which_mock:
            self.assertTrue(youtube_yt.is_ytdlp_installed())
            which_mock.assert_not_called()

    def test_is_ytdlp_installed_falls_through_without_ssh(self):
        """is_ytdlp_installed checks PATH normally when SSH routing is off."""
        with mock.patch("lib.youtube_yt.shutil.which", return_value="/usr/bin/yt-dlp"):
            self.assertTrue(youtube_yt.is_ytdlp_installed())
        with mock.patch("lib.youtube_yt.shutil.which", return_value=None):
            self.assertFalse(youtube_yt.is_ytdlp_installed())

    def test_search_call_routes_through_ssh(self):
        """search_youtube wraps the yt-dlp invocation when SSH routing is on."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        from lib.subproc import SubprocResult
        fake_result = SubprocResult(returncode=0, stdout="", stderr="")
        with mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=fake_result) as run_mock:
            youtube_yt.search_youtube("test", "2026-02-01", "2026-03-01")
        cmd = run_mock.call_args.args[0]
        self.assertEqual(cmd[0], "ssh")
        self.assertEqual(cmd[3], "--")
        self.assertEqual(cmd[4], "macmini")
        # The shell-quoted yt-dlp invocation lives at index 5
        self.assertIn("yt-dlp", cmd[5])
        self.assertIn("--ignore-config", cmd[5])
        self.assertIn("--no-cookies-from-browser", cmd[5])

    def test_search_surfaces_ssh_failure_as_error(self):
        """SSH connection failures surface as an error, not silent '0 results'."""
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        from lib.subproc import SubprocResult
        fake_result = SubprocResult(
            returncode=255,
            stdout="",
            stderr="ssh: connect to host macmini port 22: Connection refused\n",
        )
        with mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=fake_result):
            out = youtube_yt.search_youtube("test", "2026-02-01", "2026-03-01")
        self.assertIn("error", out)
        self.assertIn("Connection refused", out["error"])


class TestTranscriptSSHRouting(unittest.TestCase):
    """LAST30DAYS_YOUTUBE_SSH_HOST routes yt-dlp transcript fetches through SSH."""

    def setUp(self):
        self._saved_env = os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)

    def tearDown(self):
        os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)
        if self._saved_env is not None:
            os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = self._saved_env

    def test_ssh_helper_invokes_remote_mktemp_pipeline(self):
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        from lib.subproc import SubprocResult
        fake_vtt = "WEBVTT\nKind: captions\nLanguage: en\n\n00:00:00.000 --> 00:00:02.000\nhi\n"
        fake_result = SubprocResult(returncode=0, stdout=fake_vtt, stderr="")
        with mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=fake_result) as run_mock:
            out = youtube_yt._fetch_transcript_ytdlp_via_ssh("vid1", "macmini")
        self.assertEqual(out, fake_vtt)
        remote_script = run_mock.call_args.args[0][5]
        self.assertIn("mktemp -d", remote_script)
        self.assertIn("find ", remote_script)

    def test_fetch_transcript_uses_ssh_helper_when_routing_on(self):
        os.environ["LAST30DAYS_YOUTUBE_SSH_HOST"] = "macmini"
        fake_vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nhello there friends\n"
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp_via_ssh",
                               return_value=fake_vtt) as ssh_mock, \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp") as local_mock, \
             mock.patch.object(youtube_yt, "_fetch_transcript_direct") as direct_mock:
            result = youtube_yt.fetch_transcript("vidX", "/tmp/test")
        ssh_mock.assert_called_once_with("vidX", "macmini")
        local_mock.assert_not_called()
        direct_mock.assert_not_called()
        self.assertIn("hello there friends", result)


class TestScTranscriptFallback(unittest.TestCase):
    """ScrapeCreators fallback wiring in fetch_transcript (U1/U2)."""

    def _ytdlp_hard_fail(self, reason="HTTP Error 429: Too Many Requests"):
        def _fake(video_id, temp_dir, status=None, fast_fail=False):
            if status is not None:
                status["ytdlp_error"] = reason
            return None
        return _fake

    def test_sc_fallback_fires_on_ytdlp_hard_failure_with_token(self):
        """A yt-dlp hard failure (429) with a key falls back to ScrapeCreators."""
        status = {}
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp",
                               side_effect=self._ytdlp_hard_fail()), \
             mock.patch.object(youtube_yt, "_fetch_transcript_direct") as direct_mock, \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript",
                               return_value="scrapecreators transcript text") as sc_mock:
            result = youtube_yt.fetch_transcript("vidA", "/tmp/x", status=status, token="key123")
        sc_mock.assert_called_once_with("vidA", "key123")
        direct_mock.assert_not_called()  # hard error skips the (also-blocked) direct path
        self.assertEqual(result, "scrapecreators transcript text")

    def test_sc_rescue_logged_and_flagged_in_status(self):
        """A yt-dlp hard failure rescued by ScrapeCreators must be logged and
        flagged via status['sc_rescued'] — not just returned silently — so
        fetch_transcripts_parallel() can report the rescue instead of letting
        the batch summary read as a clean success (#831)."""
        status = {}
        logs = []
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp",
                               side_effect=self._ytdlp_hard_fail()), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript",
                               return_value="rescued transcript text"), \
             mock.patch.object(youtube_yt, "_log", side_effect=lambda m: logs.append(m)):
            result = youtube_yt.fetch_transcript("vidR", "/tmp/x", status=status, token="key123")
        self.assertEqual(result, "rescued transcript text")
        self.assertTrue(status.get("sc_rescued"))
        self.assertTrue(any("ScrapeCreators" in m and "vidR" in m for m in logs))

    def test_sc_not_called_when_ytdlp_succeeds(self):
        """No credit is spent when yt-dlp returns a transcript."""
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp",
                               return_value="WEBVTT\n\nreal captions here"), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript") as sc_mock:
            result = youtube_yt.fetch_transcript("vidB", "/tmp/x", status={}, token="key123")
        sc_mock.assert_not_called()
        self.assertIn("real captions", result)

    def test_sc_not_called_without_token(self):
        """Keyless behavior unchanged: no token means no ScrapeCreators."""
        status = {}
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp",
                               side_effect=self._ytdlp_hard_fail()), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript") as sc_mock:
            result = youtube_yt.fetch_transcript("vidC", "/tmp/x", status=status, token=None)
        sc_mock.assert_not_called()
        self.assertIsNone(result)

    def test_sc_skipped_when_proven_captionless(self):
        """A video proven to have no caption track must not spend a credit."""
        def _ytdlp_no_captions(video_id, temp_dir, status=None, fast_fail=False):
            return None  # exit-0 no captions: returns None, no ytdlp_error

        def _direct_no_tracks(video_id, status=None):
            if status is not None:
                status["no_caption_tracks"] = True
            return None

        status = {}
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_fetch_transcript_ytdlp", side_effect=_ytdlp_no_captions), \
             mock.patch.object(youtube_yt, "_fetch_transcript_direct", side_effect=_direct_no_tracks), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript") as sc_mock:
            result = youtube_yt.fetch_transcript("vidD", "/tmp/x", status=status, token="key123")
        sc_mock.assert_not_called()
        self.assertIsNone(result)

    def test_should_try_sc_transcript_predicate(self):
        self.assertTrue(youtube_yt._should_try_sc_transcript(None))
        self.assertTrue(youtube_yt._should_try_sc_transcript({}))
        self.assertTrue(youtube_yt._should_try_sc_transcript({"ytdlp_error": "429"}))
        self.assertFalse(youtube_yt._should_try_sc_transcript({"no_caption_tracks": True}))

    def test_token_threads_through_parallel(self):
        """fetch_transcripts_parallel passes the token to every fetch_transcript."""
        captured = {}

        def _fake_fetch_transcript(video_id, temp_dir, status=None, token=None, **_kwargs):
            captured[video_id] = token
            return None

        with mock.patch.object(youtube_yt, "fetch_transcript", side_effect=_fake_fetch_transcript):
            youtube_yt.fetch_transcripts_parallel(["v1", "v2"], token="tok")
        self.assertEqual(captured, {"v1": "tok", "v2": "tok"})

    def test_summary_reports_sc_rescue_not_bare_success(self):
        """Regression for #831: when every video's yt-dlp fetch fails and the
        ScrapeCreators fallback rescues all of them, the batch summary must
        not read as a bare "0 failed" success — it has to say the videos
        were rescued via the fallback, so a fully rate-limited yt-dlp run
        doesn't look like nothing went wrong."""
        logs = []

        def _rescued_fetch_transcript(video_id, temp_dir, status=None, token=None, **_kwargs):
            if status is not None:
                status["sc_rescued"] = True
            return "rescued transcript"

        with mock.patch.object(youtube_yt, "fetch_transcript",
                                side_effect=_rescued_fetch_transcript), \
             mock.patch.object(youtube_yt, "_log", side_effect=lambda m: logs.append(m)):
            results = youtube_yt.fetch_transcripts_parallel(["v1", "v2"], token="tok")

        self.assertEqual(results, {"v1": "rescued transcript", "v2": "rescued transcript"})
        summary = next(m for m in logs if m.startswith("Got transcripts for"))
        self.assertIn("2/2", summary)
        self.assertIn("0 failed", summary)
        self.assertIn("2 rescued via ScrapeCreators fallback", summary)

    def test_summary_omits_rescue_note_when_no_fallback_used(self):
        """The plain 'N/N (M failed)' format must be unchanged when no video
        needed the ScrapeCreators fallback — no rescue tag should appear."""
        logs = []

        def _plain_fetch_transcript(video_id, temp_dir, status=None, token=None, **_kwargs):
            return "a normal transcript"

        with mock.patch.object(youtube_yt, "fetch_transcript",
                                side_effect=_plain_fetch_transcript), \
             mock.patch.object(youtube_yt, "_log", side_effect=lambda m: logs.append(m)):
            youtube_yt.fetch_transcripts_parallel(["v1", "v2", "v3"], token="tok")

        summary = next(m for m in logs if m.startswith("Got transcripts for"))
        self.assertEqual(summary, "Got transcripts for 3/3 videos (0 failed)")


class TestYtdlpFastFail(unittest.TestCase):
    """Fail-fast behavior when a ScrapeCreators key is present (U3)."""

    def _transient_fail(self):
        from lib.subproc import SubprocResult
        return SubprocResult(
            returncode=1, stdout="",
            stderr="ERROR: HTTP Error 429: Too Many Requests",
        )

    def test_fast_fail_single_attempt_short_timeout(self):
        """token present -> one attempt, shortened timeout, no retry sleeps."""
        with tempfile.TemporaryDirectory() as temp_dir:
            status = {}
            with mock.patch.dict(os.environ, {"LAST30DAYS_YT_TRANSCRIPT_FAST_TIMEOUT": ""}), \
                 mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                                   return_value=self._transient_fail()) as run_mock, \
                 mock.patch.object(youtube_yt.time, "sleep") as sleep_mock:
                vtt = youtube_yt._fetch_transcript_ytdlp("vidF", temp_dir, status, fast_fail=True)
        self.assertIsNone(vtt)
        self.assertEqual(run_mock.call_count, 1)  # no retries
        self.assertEqual(run_mock.call_args.kwargs.get("timeout"), 12)
        sleep_mock.assert_not_called()
        self.assertIn("ytdlp_error", status)

    def test_no_token_retries_with_full_timeout(self):
        """token absent -> full retry budget and 30s timeout, unchanged."""
        with tempfile.TemporaryDirectory() as temp_dir:
            status = {}
            with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
                 mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                                   return_value=self._transient_fail()) as run_mock, \
                 mock.patch.object(youtube_yt.time, "sleep"):
                vtt = youtube_yt._fetch_transcript_ytdlp("vidG", temp_dir, status, fast_fail=False)
        self.assertIsNone(vtt)
        self.assertEqual(run_mock.call_count, youtube_yt._TRANSCRIPT_MAX_RETRIES + 1)
        self.assertEqual(run_mock.call_args.kwargs.get("timeout"), 30)


class TestScTranscriptParsing(unittest.TestCase):
    """ScrapeCreators transcript parse + credits warning (U4)."""

    def test_list_of_dict_segments_parsed_to_text(self):
        payload = {
            "transcript": [
                {"text": "hello there", "startMs": 0, "endMs": 1000},
                {"text": "general kenobi", "startMs": 1000, "endMs": 2000},
            ],
            "credits_remaining": 9999,
        }
        with mock.patch.object(youtube_yt.http, "get", return_value=payload):
            result = youtube_yt._sc_fetch_transcript("vidH", "key")
        self.assertIsNotNone(result)
        self.assertIn("hello there", result)
        self.assertIn("general kenobi", result)
        self.assertNotIn("startMs", result)
        self.assertNotIn("{'text'", result)

    def test_null_text_segment_does_not_emit_none(self):
        """A present-but-null text field (silent/music segment) must not become "None"."""
        payload = {
            "transcript": [
                {"text": "real words here", "startMs": 0},
                {"text": None, "startMs": 1000},
                {"text": "more real words", "startMs": 2000},
            ],
            "credits_remaining": 9999,
        }
        with mock.patch.object(youtube_yt.http, "get", return_value=payload):
            result = youtube_yt._sc_fetch_transcript("vidNull", "key")
        self.assertIsNotNone(result)
        self.assertNotIn("None", result)
        self.assertIn("real words here", result)
        self.assertIn("more real words", result)

    def test_plain_string_transcript_preserved(self):
        payload = {"transcript": "just a plain transcript string here", "credits_remaining": 9999}
        with mock.patch.object(youtube_yt.http, "get", return_value=payload):
            result = youtube_yt._sc_fetch_transcript("vidI", "key")
        self.assertIn("just a plain transcript", result)

    def test_low_credits_emits_warning(self):
        payload = {"transcript": "some transcript text", "credits_remaining": 5}
        logs = []
        with mock.patch.object(youtube_yt.http, "get", return_value=payload), \
             mock.patch.object(youtube_yt, "_log", side_effect=lambda m: logs.append(m)):
            youtube_yt._sc_fetch_transcript("vidJ", "key")
        self.assertTrue(any("credits low" in m.lower() for m in logs))

    def test_requests_preferred_language(self):
        """Without a language the endpoint can return an auto-dubbed track (#1169)."""
        payload = {"transcript": "some transcript text", "credits_remaining": 9999}
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": ""}), \
             mock.patch.object(youtube_yt.http, "get", return_value=payload) as get_mock:
            youtube_yt._sc_fetch_transcript("vidL", "key")
        self.assertEqual(get_mock.call_args.kwargs["params"]["language"], "en")

    def test_language_follows_sub_langs_setting(self):
        payload = {"transcript": "some transcript text", "credits_remaining": 9999}
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "es,en"}), \
             mock.patch.object(youtube_yt.http, "get", return_value=payload) as get_mock:
            youtube_yt._sc_fetch_transcript("vidM", "key")
        self.assertEqual(get_mock.call_args.kwargs["params"]["language"], "es")

    def test_tries_next_language_when_first_has_no_transcript(self):
        responses = [{"transcript": None}, {"transcript": "texto en español"}]
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": ""}), \
             mock.patch.object(youtube_yt.http, "get", side_effect=responses) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidN", "key")
        self.assertEqual(out, "texto en español")
        self.assertEqual(
            [c.kwargs["params"]["language"] for c in get_mock.call_args_list], ["en", "es"],
        )

    def test_default_fallback_reaches_third_language_with_one_deadline(self):
        responses = [
            {"transcript": None},
            {"transcript": None},
            {"transcript": "legendas em português"},
        ]
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": ""}), \
             mock.patch.object(youtube_yt.http, "get", side_effect=responses) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidP", "key")
        self.assertEqual(out, "legendas em português")
        self.assertEqual(
            [c.kwargs["params"]["language"] for c in get_mock.call_args_list],
            ["en", "es", "pt"],
        )
        self.assertEqual(
            len({c.kwargs["deadline_monotonic"] for c in get_mock.call_args_list}), 1,
        )
        self.assertTrue(all(c.kwargs["max_429_retries"] == 0 for c in get_mock.call_args_list))
        self.assertTrue(all(c.kwargs["owned_get"] for c in get_mock.call_args_list))

    def test_custom_language_list_deduplicates_and_stops_after_three_requests(self):
        with mock.patch.dict(
            os.environ, {"LAST30DAYS_YT_SUB_LANGS": "fr,fr,de,ja,en,es"},
        ), mock.patch.object(
            youtube_yt.http, "get", return_value={"transcript": None},
        ) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidQ", "key")
        self.assertIsNone(out)
        self.assertEqual(
            [c.kwargs["params"]["language"] for c in get_mock.call_args_list],
            ["fr", "de", "ja"],
        )

    def test_orig_codes_are_sent_to_sc_as_plain_languages(self):
        """#1314: SC never receives a yt-dlp-only `-orig` language code."""
        with mock.patch.dict(
            os.environ, {"LAST30DAYS_YT_SUB_LANGS": "en-orig,en,es"},
        ), mock.patch.object(
            youtube_yt.http, "get", return_value={"transcript": None},
        ) as get_mock:
            youtube_yt._sc_fetch_transcript("vidOrig", "key")
        self.assertEqual(
            [c.kwargs["params"]["language"] for c in get_mock.call_args_list],
            ["en", "es"],
        )

    def test_empty_caption_segments_do_not_stop_language_fallback(self):
        responses = [
            {"transcript": [{"text": None}, {"text": "  "}]},
            {"transcript": [{"text": "texto en español"}]},
        ]
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "en,es"}), \
             mock.patch.object(youtube_yt.http, "get", side_effect=responses) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidR", "key")
        self.assertEqual(out, "texto en español")
        self.assertEqual(get_mock.call_count, 2)

    def test_404_tries_next_language(self):
        responses = [
            youtube_yt.http.HTTPError("HTTP 404", status_code=404),
            {"transcript": "texto en español"},
        ]
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "en,es"}), \
             mock.patch.object(youtube_yt.http, "get", side_effect=responses) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidS", "key")
        self.assertEqual(out, "texto en español")
        self.assertEqual(get_mock.call_count, 2)

    def test_shared_deadline_stops_before_another_request(self):
        clock = {"now": 100.0}

        def first_request(*_args, **_kwargs):
            clock["now"] = 131.0
            return {"transcript": None}

        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": "en,es"}), \
             mock.patch.object(youtube_yt.time, "monotonic", side_effect=lambda: clock["now"]), \
             mock.patch.object(youtube_yt.http, "get", side_effect=first_request) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidT", "key")
        self.assertIsNone(out)
        self.assertEqual(get_mock.call_count, 1)
        self.assertEqual(get_mock.call_args.kwargs["deadline_monotonic"], 130.0)

    def test_stops_on_non_404_error(self):
        with mock.patch.dict(os.environ, {"LAST30DAYS_YT_SUB_LANGS": ""}), \
             mock.patch.object(
                 youtube_yt.http, "get",
                 side_effect=youtube_yt.http.HTTPError("HTTP 429", status_code=429),
             ) as get_mock:
            out = youtube_yt._sc_fetch_transcript("vidO", "key")
        self.assertIsNone(out)
        self.assertEqual(get_mock.call_count, 1)

    def test_healthy_credits_no_warning(self):
        payload = {"transcript": "some transcript text", "credits_remaining": 9999}
        logs = []
        with mock.patch.object(youtube_yt.http, "get", return_value=payload), \
             mock.patch.object(youtube_yt, "_log", side_effect=lambda m: logs.append(m)):
            youtube_yt._sc_fetch_transcript("vidK", "key")
        self.assertFalse(any("credits low" in m.lower() for m in logs))


class TestYoutubeCommentsGating(unittest.TestCase):
    """The legacy ScrapeCreators comment path, which applies only when yt-dlp
    is absent. With yt-dlp installed, comments are free and need no opt-in —
    see tests/test_youtube_comments_ytdlp.py."""

    def test_off_with_key_and_no_include_sources(self):
        """SC path: key without INCLUDE_SOURCES does NOT fetch comments."""
        from lib import env
        with mock.patch.object(env, "is_ytdlp_available", return_value=False):
            self.assertFalse(env.is_youtube_comments_available({"SCRAPECREATORS_API_KEY": "k"}))

    def test_on_with_include_sources(self):
        from lib import env
        cfg = {"SCRAPECREATORS_API_KEY": "k", "INCLUDE_SOURCES": "youtube_comments"}
        with mock.patch.object(env, "is_ytdlp_available", return_value=False):
            self.assertTrue(env.is_youtube_comments_available(cfg))

    def test_unavailable_without_key(self):
        """SC path: no key and no yt-dlp means no comments at all."""
        from lib import env
        with mock.patch.object(env, "is_ytdlp_available", return_value=False):
            self.assertFalse(env.is_youtube_comments_available({"INCLUDE_SOURCES": "youtube_comments"}))

    def test_tiktok_comments_still_opt_in(self):
        """Regression: TikTok comments must STILL require INCLUDE_SOURCES."""
        from lib import env
        self.assertFalse(
            env.is_tiktok_comments_available({"SCRAPECREATORS_API_KEY": "k"})
        )
        self.assertTrue(env.is_tiktok_comments_available(
            {"SCRAPECREATORS_API_KEY": "k", "INCLUDE_SOURCES": "tiktok_comments"}
        ))


class TestYouTubeSearchTimeoutAndCache(unittest.TestCase):
    """Comparison-mode load: timeouts, status honesty, and in-run dedup."""

    def setUp(self):
        youtube_yt.reset_search_cache()

    def _fake_result(self, stdout: str = "", returncode: int = 0, stderr: str = ""):
        from lib.subproc import SubprocResult
        return SubprocResult(returncode=returncode, stdout=stdout, stderr=stderr)

    def test_search_nonzero_exit_reports_error_not_empty(self):
        stderr = (
            "ERROR: [youtube] abc123: Sign in to confirm you're not a bot. "
            "Use --cookies-from-browser or --cookies for the authentication.\n"
        )
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(
                 youtube_yt.subproc, "run_with_timeout",
                 return_value=self._fake_result(returncode=1, stderr=stderr),
             ):
            out = youtube_yt.search_youtube("Vuori", "2026-06-01", "2026-07-01")
        self.assertEqual(out.get("items"), [])
        self.assertIn("not a bot", out.get("error") or "")
        self.assertEqual(
            youtube_yt.classify_run_failure(out["error"]),
            youtube_yt.health.RATE_LIMITED,
        )

    def test_sc_fallback_results_clear_ytdlp_search_failure(self):
        from lib import pipeline, schema
        video = {"id": "abc123", "title": "Vuori review", "url": "https://www.youtube.com/watch?v=abc123"}
        with mock.patch.object(pipeline, "which", return_value="/usr/bin/yt-dlp"), \
             mock.patch.object(
                 youtube_yt, "search_and_transcribe",
                 return_value={"items": [], "error": "yt-dlp search failed: ERROR: Sign in to confirm you're not a bot"},
             ), \
             mock.patch.object(youtube_yt, "search_youtube_sc", return_value={"items": [video]}), \
             mock.patch.object(pipeline.env, "is_youtube_comments_available", return_value=False):
            items, artifact = pipeline._retrieve_stream_impl(
                topic="Vuori",
                subquery=schema.SubQuery(label="q", search_query="Vuori", ranking_query="Vuori", sources=["youtube"]),
                source="youtube",
                config={"SCRAPECREATORS_API_KEY": "k"},
                depth="default",
                date_range=("2026-06-01", "2026-07-01"),
                runtime=schema.ProviderRuntime(reasoning_provider="mock", planner_model="mock", rerank_model="mock"),
                mock=False,
            )
        self.assertEqual(items, [video])
        self.assertNotIn("_source_outcome", artifact)
        self.assertEqual(
            artifact["_source_outcome_if_empty"]["state"],
            youtube_yt.health.RATE_LIMITED,
        )

    def _run_sc_fallback_report(
        self, video, *, initial_empty=False, depth="quick", retry_video=None,
        search_error="yt-dlp search failed: Sign in to confirm you're not a bot",
    ):
        from lib import pipeline

        retrieve = pipeline._retrieve_stream
        calls = 0

        def retrieve_live_youtube(*args, **kwargs):
            nonlocal calls
            calls += 1
            if initial_empty and calls == 1:
                return [], {}
            return retrieve(*args, **{**kwargs, "mock": False})

        plan = {
            "intent": "general",
            "freshness_mode": "balanced_recent",
            "cluster_mode": "story",
            "subqueries": [{
                "label": "primary",
                "search_query": "Vuori",
                "ranking_query": "Vuori",
                "sources": ["youtube"],
            }],
            "source_weights": {"youtube": 1.0},
        }
        sc_results = [{"items": [video]}]
        if retry_video is not None:
            sc_results.append({"items": [retry_video]})
        with mock.patch.object(pipeline, "which", return_value="/usr/bin/yt-dlp"), \
             mock.patch.object(pipeline, "_retrieve_stream", side_effect=retrieve_live_youtube), \
             mock.patch.object(
                 youtube_yt, "search_and_transcribe",
                 return_value={"items": [], "error": search_error},
             ), \
             mock.patch.object(
                 youtube_yt, "search_youtube_sc",
                 side_effect=sc_results if retry_video is not None else None,
                 return_value=sc_results[0],
             ) as sc_search, \
             mock.patch.object(pipeline.env, "is_youtube_comments_available", return_value=False):
            report = pipeline.run(
                topic="Vuori",
                config={"SCRAPECREATORS_API_KEY": "k"},
                depth=depth,
                requested_sources=["youtube"],
                mock=True,
                external_plan=plan,
                as_of_date="2026-07-01",
            )
        return report, sc_search.call_count

    def test_sc_fallback_without_usable_video_preserves_search_failure_in_coverage(self):
        from lib import render, schema

        report, _ = self._run_sc_fallback_report({
            "id": "abc123",
            "title": "Vuori review",
            "url": "https://www.youtube.com/watch?v=abc123",
            "date": "2026-05-01",
            "transcript_snippet": "",
        })

        self.assertEqual(report.items_by_source.get("youtube"), [])
        self.assertEqual(report.source_status["youtube"].state, schema.RATE_LIMITED)
        self.assertIn("not a bot", report.source_status["youtube"].detail)
        self.assertIn("rate-limited", "\n".join(render._render_source_coverage(report)))

    def test_sc_fallback_with_usable_video_reports_recovered_coverage(self):
        from lib import health, render

        report, _ = self._run_sc_fallback_report({
            "id": "abc123",
            "title": "Vuori review",
            "url": "https://www.youtube.com/watch?v=abc123",
            "date": "2026-06-15",
            "transcript_snippet": "",
        })

        self.assertEqual(report.source_status["youtube"].state, health.OK)
        self.assertEqual(len(report.items_by_source["youtube"]), 1)
        self.assertEqual("\n".join(render._render_source_coverage(report)),
                         "## Source Coverage\n\n- YouTube: 1 item")

    def test_sc_fallback_retry_without_usable_video_preserves_search_failure(self):
        from lib import schema

        report, _ = self._run_sc_fallback_report({
            "id": "abc123",
            "title": "Vuori review",
            "url": "https://www.youtube.com/watch?v=abc123",
            "date": "2026-05-01",
            "transcript_snippet": "",
        }, initial_empty=True, depth="default")

        self.assertEqual(report.source_status["youtube"].state, schema.RATE_LIMITED)
        self.assertIn("not a bot", report.source_status["youtube"].detail)

    def test_sc_fallback_transient_failure_recovers_on_thin_retry(self):
        from lib import health

        old = {
            "id": "old", "title": "Vuori archive", "date": "2026-05-01",
            "url": "https://www.youtube.com/watch?v=old", "transcript_snippet": "",
        }
        recent = {
            "id": "recent", "title": "Vuori review", "date": "2026-06-15",
            "url": "https://www.youtube.com/watch?v=recent", "transcript_snippet": "",
        }
        for search_error in (
            "yt-dlp search failed: connection reset",
            "yt-dlp search failed: HTTP Error 503",
        ):
            with self.subTest(search_error=search_error):
                report, calls = self._run_sc_fallback_report(
                    old, depth="default", retry_video=recent,
                    search_error=search_error,
                )
                self.assertEqual(calls, 2)
                self.assertEqual(report.source_status["youtube"].state, health.OK)
                self.assertEqual(
                    [item.item_id for item in report.items_by_source["youtube"]],
                    ["recent"],
                )

    def test_sc_fallback_transient_failure_survives_unusable_thin_retry(self):
        from lib import health

        old = {
            "id": "old", "title": "Vuori archive", "date": "2026-05-01",
            "url": "https://www.youtube.com/watch?v=old", "transcript_snippet": "",
        }
        report, calls = self._run_sc_fallback_report(
            old, depth="default", retry_video=old,
            search_error="yt-dlp search failed: connection reset",
        )

        self.assertEqual(calls, 2)
        self.assertEqual(report.source_status["youtube"].state, health.UNREACHABLE)
        self.assertIn("connection reset", report.source_status["youtube"].detail)

    def test_sc_fallback_quick_transient_failure_remains_visible(self):
        from lib import health

        old = {
            "id": "old", "title": "Vuori archive", "date": "2026-05-01",
            "url": "https://www.youtube.com/watch?v=old", "transcript_snippet": "",
        }
        report, calls = self._run_sc_fallback_report(
            old, search_error="yt-dlp search failed: connection reset",
        )

        self.assertEqual(calls, 1)
        self.assertEqual(report.source_status["youtube"].state, health.UNREACHABLE)
        self.assertIn("youtube", report.errors_by_source)

    def test_unrecovered_stream_remains_partial_when_another_stream_has_videos(self):
        from lib import health, pipeline

        fresh = [{
            "id": f"recent-{index}", "title": title,
            "url": f"https://www.youtube.com/watch?v=recent-{index}",
            "date": "2026-06-15", "relevance": 1.0,
        } for index, title in enumerate((
            "Vuori earnings report", "Vuori trail running gear review",
            "Vuori store opening Toronto",
        ))]
        stale = [{
            "id": "old", "title": "Vuori archive", "date": "2026-05-01",
            "url": "https://www.youtube.com/watch?v=old", "transcript_snippet": "",
        }]

        def retrieve_stream(*_args, **kwargs):
            if kwargs["subquery"].label == "usable":
                return fresh, {}
            return stale, {"_source_outcome_if_empty": {
                "state": health.UNREACHABLE,
                "detail": "yt-dlp search failed: connection reset",
                "attempted": True,
            }}

        plan = {
            "intent": "general", "freshness_mode": "balanced_recent",
            "cluster_mode": "story",
            "subqueries": [
                {"label": label, "search_query": "Vuori", "ranking_query": "Vuori", "sources": ["youtube"]}
                for label in ("usable", "stale")
            ],
            "source_weights": {"youtube": 1.0},
        }
        with mock.patch.object(pipeline, "_retrieve_stream", side_effect=retrieve_stream) as search:
            report = pipeline.run(
                topic="Vuori", config={}, depth="default",
                requested_sources=["youtube"], mock=True,
                external_plan=plan, as_of_date="2026-07-01",
            )

        self.assertEqual(search.call_count, 2)
        self.assertEqual(report.source_status["youtube"].state, health.PARTIAL)
        self.assertEqual(report.source_status["youtube"].items_returned, 3)
        self.assertIn("connection reset", report.source_status["youtube"].detail)

    def test_sc_fallback_auth_and_rate_limit_failures_skip_thin_retry(self):
        from lib import health

        old = {
            "id": "old", "title": "Vuori archive", "date": "2026-05-01",
            "url": "https://www.youtube.com/watch?v=old", "transcript_snippet": "",
        }
        recent = {
            "id": "recent", "title": "Vuori review", "date": "2026-06-15",
            "url": "https://www.youtube.com/watch?v=recent", "transcript_snippet": "",
        }
        for search_error, state in (
            ("yt-dlp search failed: Sign in to confirm you're not a bot", health.RATE_LIMITED),
            ("yt-dlp search failed: login required", health.AUTH_FAILED),
        ):
            with self.subTest(state=state):
                report, calls = self._run_sc_fallback_report(
                    old, depth="default", retry_video=recent, search_error=search_error,
                )
                self.assertEqual(calls, 1)
                self.assertEqual(report.source_status["youtube"].state, state)

    def _run_keyless_search_report(self, responses, *, depth="default"):
        from lib import pipeline

        retrieve = pipeline._retrieve_stream

        def retrieve_live_youtube(*args, **kwargs):
            return retrieve(*args, **{**kwargs, "mock": False})

        plan = {
            "intent": "general", "freshness_mode": "balanced_recent",
            "cluster_mode": "story",
            "subqueries": [{
                "label": "primary", "search_query": "Vuori",
                "ranking_query": "Vuori", "sources": ["youtube"],
            }],
            "source_weights": {"youtube": 1.0},
        }
        with mock.patch.object(pipeline, "which", return_value="/usr/bin/yt-dlp"), \
             mock.patch.object(pipeline, "_retrieve_stream", side_effect=retrieve_live_youtube), \
             mock.patch.object(youtube_yt, "search_and_transcribe", side_effect=responses) as search, \
             mock.patch.object(youtube_yt, "search_youtube_sc") as sc_search:
            report = pipeline.run(
                topic="Vuori", config={}, depth=depth,
                requested_sources=["youtube"], mock=True,
                external_plan=plan, as_of_date="2026-07-01",
            )
        return report, search.call_count, sc_search.call_count

    def test_keyless_transient_search_failure_recovers_on_thin_retry(self):
        from lib import health

        recent = {
            "id": "recent", "title": "Vuori review", "date": "2026-06-15",
            "url": "https://www.youtube.com/watch?v=recent",
        }
        report, calls, sc_calls = self._run_keyless_search_report([
            {"items": [], "error": "yt-dlp search failed: connection reset"},
            {"items": [recent]},
        ])

        self.assertEqual((calls, sc_calls), (2, 0))
        self.assertEqual(report.source_status["youtube"].state, health.OK)
        self.assertEqual([item.item_id for item in report.items_by_source["youtube"]], ["recent"])

    def test_keyless_transient_search_failure_survives_failed_thin_retry(self):
        from lib import health

        failure = {"items": [], "error": "yt-dlp search failed: connection reset"}
        report, calls, sc_calls = self._run_keyless_search_report([failure, failure])

        self.assertEqual((calls, sc_calls), (2, 0))
        self.assertEqual(report.source_status["youtube"].state, health.UNREACHABLE)
        self.assertIn("connection reset", report.source_status["youtube"].detail)

    def test_keyless_auth_and_rate_limit_failures_skip_thin_retry(self):
        from lib import health

        for error, state in (
            ("yt-dlp search failed: Sign in to confirm you're not a bot", health.RATE_LIMITED),
            ("yt-dlp search failed: login required", health.AUTH_FAILED),
        ):
            with self.subTest(state=state):
                report, calls, sc_calls = self._run_keyless_search_report([
                    {"items": [], "error": error},
                    {"items": [{"id": "recent", "title": "Vuori review", "date": "2026-06-15"}]},
                ])
                self.assertEqual((calls, sc_calls), (1, 0))
                self.assertEqual(report.source_status["youtube"].state, state)

    def test_search_zero_exit_with_no_output_is_clean_empty(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(
                 youtube_yt.subproc, "run_with_timeout",
                 return_value=self._fake_result(),
             ):
            out = youtube_yt.search_youtube("Vuori", "2026-06-01", "2026-07-01")
        self.assertEqual(out, {"items": []})

    def test_search_timeout_reports_timeout_error_not_empty(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.dict(os.environ, {"LAST30DAYS_YT_SEARCH_TIMEOUT": "1"}), \
             mock.patch.object(
                 youtube_yt.subproc, "run_with_timeout",
                 side_effect=youtube_yt.subproc.SubprocTimeout("boom"),
             ):
            out = youtube_yt.search_youtube("Vuori", "2026-06-01", "2026-07-01")
        self.assertEqual(out.get("items"), [])
        self.assertIn("timed out", (out.get("error") or "").lower())
        self.assertEqual(
            youtube_yt.classify_run_failure(out["error"]),
            youtube_yt.health.TIMEOUT,
        )

    def test_search_timeout_env_is_passed_to_subprocess(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.dict(os.environ, {"LAST30DAYS_YT_SEARCH_TIMEOUT": "7"}), \
             mock.patch.object(
                 youtube_yt.subproc, "run_with_timeout",
                 return_value=self._fake_result(),
             ) as run_mock:
            youtube_yt.search_youtube("Alo Yoga", "2026-06-01", "2026-07-01")
        self.assertEqual(run_mock.call_args.kwargs.get("timeout"), 7.0)

    def test_identical_searches_are_cached_within_run(self):
        video = {
            "id": "abc123",
            "title": "Vuori review",
            "view_count": 100,
            "like_count": 1,
            "comment_count": 0,
            "upload_date": "20260615",
            "description": "desc",
            "channel": "Tester",
        }
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(
                 youtube_yt.subproc, "run_with_timeout",
                 return_value=self._fake_result(stdout=json.dumps(video) + "\n"),
             ) as run_mock:
            first = youtube_yt.search_youtube("Vuori", "2026-06-01", "2026-07-01")
            second = youtube_yt.search_youtube("Vuori", "2026-06-01", "2026-07-01")
            self.assertEqual(first, second)
            second["items"][0]["title"] = "mutated"
            second["items"][0]["engagement"]["views"] = -1
            third = youtube_yt.search_youtube("Vuori", "2026-06-01", "2026-07-01")
        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(len(first["items"]), 1)
        self.assertEqual(len(second["items"]), 1)
        self.assertEqual(first["items"][0]["video_id"], second["items"][0]["video_id"])
        self.assertEqual(first["items"][0]["title"], "Vuori review")
        self.assertEqual(third, first)
        self.assertEqual(third["items"][0]["engagement"]["views"], 100)

    def test_timeout_errors_are_not_cached(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(
                 youtube_yt.subproc, "run_with_timeout",
                 side_effect=youtube_yt.subproc.SubprocTimeout("boom"),
             ) as run_mock:
            youtube_yt.search_youtube("lululemon", "2026-06-01", "2026-07-01")
            youtube_yt.search_youtube("lululemon", "2026-06-01", "2026-07-01")
        self.assertEqual(run_mock.call_count, 2)

    def test_waiter_receives_leader_result_without_synthetic_timeout(self):
        """A coalesced waiter must not invent a timeout while the leader runs."""
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from lib.subproc import SubprocResult

        video = {
            "id": "waiter1",
            "title": "Vuori review",
            "view_count": 10,
            "like_count": 1,
            "comment_count": 0,
            "upload_date": "20260615",
            "description": "desc",
            "channel": "Tester",
        }
        started = threading.Event()
        release = threading.Event()
        contender_reached = threading.Event()

        def slow_run(cmd, timeout=None):
            if started.is_set():
                contender_reached.set()
            started.set()
            self.assertTrue(release.wait(timeout=5), "leader was not released")
            return SubprocResult(
                returncode=0, stdout=json.dumps(video) + "\n", stderr="",
            )

        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", side_effect=slow_run) as run_mock, \
             ThreadPoolExecutor(max_workers=2) as pool:
            leader = pool.submit(youtube_yt.search_youtube, "Vuori", "2026-06-01", "2026-07-01")
            try:
                self.assertTrue(started.wait(timeout=5), "leader did not start yt-dlp")
                with youtube_yt._search_cache_lock:
                    [(event, _slot)] = youtube_yt._search_inflight.values()
                real_wait = event.wait

                def observed_wait(timeout=None):
                    contender_reached.set()
                    return real_wait(timeout)

                with mock.patch.object(event, "wait", side_effect=observed_wait) as wait_mock:
                    waiter = pool.submit(youtube_yt.search_youtube, "Vuori", "2026-06-01", "2026-07-01")
                    self.assertTrue(contender_reached.wait(timeout=5), "second caller did not reach wait or yt-dlp")
                    self.assertEqual(run_mock.call_count, 1)
                    wait_mock.assert_called_once_with()
                    self.assertFalse(leader.done())
                    self.assertFalse(waiter.done())
                    release.set()
                    results = [leader.result(timeout=5), waiter.result(timeout=5)]
            finally:
                release.set()

        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        for result in results:
            self.assertNotIn("error", result)
            self.assertEqual([item["video_id"] for item in result["items"]], ["waiter1"])
            self.assertEqual(result["items"][0]["engagement"], {"views": 10, "likes": 1, "comments": 0})

    def test_stale_leader_after_reset_does_not_pop_newer_inflight(self):
        """A leader that outlives reset_search_cache must not drop the new slot."""
        import threading

        key = ("ownership", 8, "2026-06-01", "2026-07-01", None)
        old_event = threading.Event()
        old_slot: list = [None]
        new_event = threading.Event()
        new_slot: list = [None]

        with youtube_yt._search_cache_lock:
            youtube_yt._search_inflight[key] = (old_event, old_slot)

        youtube_yt.reset_search_cache()
        with youtube_yt._search_cache_lock:
            youtube_yt._search_inflight[key] = (new_event, new_slot)

        youtube_yt._finish_search_slot(
            key,
            {"items": [{"video_id": "old"}]},
            event=old_event,
            slot=old_slot,
        )

        with youtube_yt._search_cache_lock:
            current = youtube_yt._search_inflight.get(key)
            cached = youtube_yt._search_cache.get(key)

        self.assertIsNotNone(current)
        self.assertIs(current[1], new_slot)
        self.assertIsNone(cached)
        self.assertTrue(old_event.is_set())
        self.assertEqual(old_slot[0]["items"][0]["video_id"], "old")

    def test_multi_query_preserves_timeout_over_later_empty(self):
        responses = [
            {"items": [], "error": "Search timed out after 1s"},
            {"items": []},
        ]

        def fake_search(*_args, **_kwargs):
            return responses.pop(0)

        with mock.patch.object(youtube_yt, "expand_youtube_queries", return_value=["a", "b"]), \
             mock.patch.object(youtube_yt, "search_youtube", side_effect=fake_search):
            out = youtube_yt.search_and_transcribe(
                "topic", "2026-06-01", "2026-07-01", depth="default",
            )
        self.assertEqual(out.get("items"), [])
        self.assertIn("timed out", (out.get("error") or "").lower())
        self.assertEqual(
            youtube_yt.classify_run_failure(out["error"]),
            youtube_yt.health.TIMEOUT,
        )

    def test_bundle_records_timeout_not_no_results(self):
        from lib import health, schema

        bundle = schema.RetrievalBundle()
        bundle.mark_attempted("youtube")
        state = youtube_yt.classify_run_failure("Search timed out after 1s")
        bundle.record_failure("youtube", state, "Search timed out after 1s")
        bundle.add_items("main", "youtube", [])
        self.assertEqual(bundle.source_status["youtube"].state, health.TIMEOUT)
        self.assertNotEqual(bundle.source_status["youtube"].state, schema.NO_RESULTS)


class TestYtdlpPlayerClient(unittest.TestCase):
    """#1052: merge player_client into a single youtube extractor-args."""

    def setUp(self):
        self._saved = os.environ.pop("LAST30DAYS_YT_PLAYER_CLIENT", None)

    def tearDown(self):
        os.environ.pop("LAST30DAYS_YT_PLAYER_CLIENT", None)
        if self._saved is not None:
            os.environ["LAST30DAYS_YT_PLAYER_CLIENT"] = self._saved

    def test_default_android_on_search(self):
        cmd = ["yt-dlp", "--ignore-config", "ytsearch5:test"]
        out = youtube_yt._inject_youtube_player_client(cmd)
        self.assertIn("--extractor-args", out)
        self.assertIn("youtube:player_client=android", out)

    def test_empty_env_disables(self):
        os.environ["LAST30DAYS_YT_PLAYER_CLIENT"] = ""
        cmd = ["yt-dlp", "--ignore-config", "ytsearch5:test"]
        self.assertEqual(youtube_yt._inject_youtube_player_client(cmd), cmd)

    def test_merges_into_existing_youtube_extractor_args(self):
        cmd = [
            "yt-dlp",
            "--extractor-args",
            "youtube:comment_sort=top;max_comments=5,all,5",
            "--write-comments",
            "https://www.youtube.com/watch?v=abc",
        ]
        out = youtube_yt._inject_youtube_player_client(cmd)
        self.assertEqual(out.count("--extractor-args"), 1)
        spec = out[out.index("--extractor-args") + 1]
        self.assertTrue(spec.startswith("youtube:"))
        self.assertIn("comment_sort=top", spec)
        self.assertIn("player_client=android", spec)

    def test_version_cmd_untouched(self):
        cmd = ["yt-dlp", "--version"]
        self.assertEqual(youtube_yt._inject_youtube_player_client(cmd), cmd)


class TestYoutubeProxy(unittest.TestCase):
    """_ytdlp_proxy reads YOUTUBE_PROXY / YT_PROXY and wrap_ytdlp_cmd injects it."""

    def test_no_env_returns_none(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("YOUTUBE_PROXY", None)
            os.environ.pop("YT_PROXY", None)
            self.assertIsNone(youtube_yt._ytdlp_proxy())

    def test_youtube_proxy_env(self):
        with mock.patch.dict(os.environ, {"YOUTUBE_PROXY": "socks5://127.0.0.1:1080"}, clear=False):
            os.environ.pop("YT_PROXY", None)
            self.assertEqual(youtube_yt._ytdlp_proxy(), "socks5://127.0.0.1:1080")

    def test_yt_proxy_alias(self):
        with mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:3128"}, clear=False):
            os.environ.pop("YOUTUBE_PROXY", None)
            self.assertEqual(youtube_yt._ytdlp_proxy(), "http://proxy:3128")

    def test_youtube_proxy_takes_precedence_over_yt_proxy(self):
        with mock.patch.dict(os.environ, {"YOUTUBE_PROXY": "socks5://a:1", "YT_PROXY": "http://b:2"}, clear=False):
            self.assertEqual(youtube_yt._ytdlp_proxy(), "socks5://a:1")

    def test_empty_env_returns_none(self):
        with mock.patch.dict(os.environ, {"YOUTUBE_PROXY": "   "}, clear=False):
            os.environ.pop("YT_PROXY", None)
            self.assertIsNone(youtube_yt._ytdlp_proxy())

    def test_wrap_cmd_injects_proxy(self):
        env_patch = {"YOUTUBE_PROXY": "socks5://127.0.0.1:1080"}
        with mock.patch.dict(os.environ, env_patch, clear=False):
            os.environ.pop("YT_PROXY", None)
            os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)
            cmd = ["yt-dlp", "--ignore-config", "ytsearch5:test", "--dump-json"]
            result = youtube_yt.wrap_ytdlp_cmd(cmd)
        self.assertIn("--proxy", result)
        self.assertIn("socks5://127.0.0.1:1080", result)

    def test_wrap_cmd_no_proxy_when_unset(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("YOUTUBE_PROXY", None)
            os.environ.pop("YT_PROXY", None)
            os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)
            cmd = ["yt-dlp", "--ignore-config", "ytsearch5:test", "--dump-json"]
            result = youtube_yt.wrap_ytdlp_cmd(cmd)
        self.assertNotIn("--proxy", result)


class TestYouTubeUploadDateFallback(unittest.TestCase):
    """A relevance search full of old catalog videos retries with YouTube's upload-date filter."""

    def setUp(self):
        youtube_yt.reset_search_cache()
        self.addCleanup(youtube_yt.reset_search_cache)
        today = datetime.now(timezone.utc).date()
        self.TO = today.isoformat()
        self.FROM = (today - timedelta(days=30)).isoformat()
        self.recent = [(today - timedelta(days=n)).isoformat() for n in (1, 2)]

    @staticmethod
    def _stdout(prefix, dates):
        return "\n".join(
            json.dumps({
                "id": f"{prefix}{i}", "title": f"Kanye West video {i}", "view_count": 100 + i,
                "like_count": 1, "comment_count": 1, "upload_date": d.replace("-", ""),
                "description": "desc",
            })
            for i, d in enumerate(dates)
        )

    def _search(self, relevance_dates, filtered_dates, freshness_mode="strict_recent",
                from_date=None, to_date=None, relevance_rc=0, relevance_stderr="",
                filtered_rc=0, filtered_stderr=""):
        from lib.subproc import SubprocResult
        calls = []

        def _run(cmd, timeout, **_kwargs):
            calls.append(cmd)
            if any("youtube.com/results" in arg for arg in cmd):
                return SubprocResult(
                    returncode=filtered_rc, stdout=self._stdout("new", filtered_dates),
                    stderr=filtered_stderr,
                )
            return SubprocResult(
                returncode=relevance_rc, stdout=self._stdout("old", relevance_dates),
                stderr=relevance_stderr,
            )

        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt, "_ytdlp_ssh_host", return_value=None), \
             mock.patch.object(youtube_yt, "_run_ytdlp", side_effect=_run):
            out = youtube_yt.search_youtube(
                "Kanye West", from_date or self.FROM, to_date or self.TO,
                freshness_mode=freshness_mode,
            )
        return out, calls

    def test_catalog_topic_returns_recent_uploads_from_filtered_search(self):
        out, calls = self._search(["2010-11-22", "2013-06-18"], self.recent)
        self.assertEqual({i["video_id"] for i in out["items"]}, {"new0", "new1"})
        self.assertEqual(len(calls), 2)
        url = next(arg for arg in calls[1] if "youtube.com/results" in arg)
        self.assertIn("search_query=kanye+west", url.lower())
        self.assertIn("sp=EgIIBA%3D%3D", url)  # "this month"

    def test_week_window_uses_this_week_filter(self):
        from_date = (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()
        _, calls = self._search(["2010-11-22"], self.recent, from_date=from_date)
        url = next(arg for arg in calls[1] if "youtube.com/results" in arg)
        self.assertIn("sp=EgIIAw%3D%3D", url)

    def test_filtered_results_merge_with_in_window_relevance_hits(self):
        out, _ = self._search([self.recent[0], "2010-11-22"], [self.recent[1]])
        self.assertEqual({i["video_id"] for i in out["items"]}, {"old0", "new0"})

    def test_no_fallback_when_relevance_search_already_has_three_recent(self):
        out, calls = self._search(self.recent + [self.recent[0]], self.recent)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(out["items"]), 3)

    def test_no_fallback_for_evergreen_topics(self):
        out, calls = self._search(["2010-11-22", "2013-06-18"], self.recent, freshness_mode="evergreen_ok")
        self.assertEqual(len(calls), 1)
        self.assertEqual({i["video_id"] for i in out["items"]}, {"old0", "old1"})

    def test_age_restricted_result_does_not_block_the_fallback(self):
        """One age-gated video in the results is not a bot block."""
        out, calls = self._search(
            ["2010-11-22"], self.recent, relevance_rc=1,
            relevance_stderr="ERROR: [youtube] abc: Sign in to confirm your age. Use --cookies",
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual({i["video_id"] for i in out["items"]}, {"new0", "new1"})

    def test_all_age_gated_relevance_hits_still_reach_the_fallback(self):
        """Every hit age-gated leaves stdout empty; the retry must still run."""
        out, calls = self._search(
            [], self.recent, relevance_rc=1,
            relevance_stderr="ERROR: [youtube] abc: Sign in to confirm your age. Use --cookies",
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual({i["video_id"] for i in out["items"]}, {"new0", "new1"})
        self.assertNotIn("error", out)

    def test_failed_retry_is_reported_instead_of_a_quiet_zero(self):
        out, calls = self._search(
            ["2010-11-22"], [], filtered_rc=1,
            filtered_stderr="ERROR: HTTP Error 429: Too Many Requests",
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(out["items"], [])
        self.assertIn("upload-date search failed", out["error"])

    def test_failed_retry_keeps_relevance_hits_without_an_error(self):
        out, _ = self._search(
            [self.recent[0]], [], filtered_rc=1,
            filtered_stderr="ERROR: HTTP Error 429: Too Many Requests",
        )
        self.assertEqual([i["video_id"] for i in out["items"]], ["old0"])
        self.assertNotIn("error", out)

    def test_bot_block_skips_the_fallback(self):
        _, calls = self._search(
            ["2010-11-22"], self.recent, relevance_rc=1,
            relevance_stderr="ERROR: [youtube] abc: Sign in to confirm you're not a bot.",
        )
        self.assertEqual(len(calls), 1)

    def test_no_fallback_for_past_as_of_window(self):
        """YouTube's upload filters count back from now, so a past window cannot use them."""
        out, calls = self._search(["2010-11-22"], ["2024-03-01"], from_date="2024-02-01", to_date="2024-03-02")
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["items"], [])


class TestYouTubeDateWindowByFreshnessMode(unittest.TestCase):
    """Out-of-window soft fallback is scoped to evergreen_ok (recent topics stay honest)."""

    FROM = "2026-09-11"
    TO = "2026-10-11"

    def setUp(self):
        youtube_yt.reset_search_cache()
        self.addCleanup(youtube_yt.reset_search_cache)

    def _ytdlp_stdout(self, dates):
        videos = [
            {
                "id": f"v{i}", "title": f"Ghostty video {i}", "view_count": 100 + i,
                "like_count": 1, "comment_count": 1, "upload_date": d.replace("-", ""),
                "description": "desc",
            }
            for i, d in enumerate(dates)
        ]
        return "\n".join(json.dumps(v) for v in videos)

    def _search(self, dates, freshness_mode, to_date=None):
        from lib.subproc import SubprocResult
        result = SubprocResult(returncode=0, stdout=self._ytdlp_stdout(dates), stderr="")
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=result):
            return youtube_yt.search_youtube(
                "Ghostty terminal", self.FROM, to_date or self.TO, freshness_mode=freshness_mode,
            )

    def test_ytdlp_balanced_recent_with_no_in_range_videos_keeps_nothing(self):
        out = self._search(["2017-03-01", "2020-05-05"], "balanced_recent")
        self.assertEqual(out["items"], [])

    def test_ytdlp_strict_recent_keeps_only_in_range_videos(self):
        out = self._search(["2026-10-01", "2017-03-01", "2020-05-05"], "strict_recent")
        self.assertEqual([i["video_id"] for i in out["items"]], ["v0"])

    def test_ytdlp_evergreen_ok_still_keeps_older_videos(self):
        out = self._search(["2017-03-01", "2020-05-05"], "evergreen_ok")
        self.assertEqual({i["video_id"] for i in out["items"]}, {"v0", "v1"})

    def test_ytdlp_unknown_mode_keeps_todays_soft_fallback(self):
        out = self._search(["2017-03-01", "2020-05-05"], None)
        self.assertEqual({i["video_id"] for i in out["items"]}, {"v0", "v1"})

    def test_ytdlp_in_range_path_unchanged_when_three_or_more_recent(self):
        dates = ["2026-10-01", "2026-10-02", "2026-10-03", "2017-03-01"]
        for mode in ("balanced_recent", "evergreen_ok", None):
            youtube_yt.reset_search_cache()
            out = self._search(dates, mode)
            self.assertEqual({i["video_id"] for i in out["items"]}, {"v0", "v1", "v2"}, mode)

    def test_ytdlp_search_cache_does_not_leak_across_freshness_modes(self):
        dates = ["2017-03-01", "2020-05-05"]
        self.assertEqual(len(self._search(dates, "evergreen_ok")["items"]), 2)
        self.assertEqual(self._search(dates, "balanced_recent")["items"], [])

    def test_ytdlp_search_cache_separates_end_dates_in_both_orders(self):
        dates = ["2026-10-01", self.TO, "2026-10-20"]
        for end_dates in (("2026-10-01", self.TO), (self.TO, "2026-10-01")):
            with self.subTest(end_dates=end_dates):
                youtube_yt.reset_search_cache()
                results = {
                    end: self._search(dates, "evergreen_ok", to_date=end)
                    for end in end_dates
                }
                self.assertEqual(
                    {i["video_id"] for i in results["2026-10-01"]["items"]}, {"v0"},
                )
                self.assertEqual(
                    {i["video_id"] for i in results[self.TO]["items"]}, {"v0", "v1"},
                )

    def test_ytdlp_inflight_searches_separate_end_dates(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from lib.subproc import SubprocResult

        started = threading.Event()
        release = threading.Event()
        result = SubprocResult(
            returncode=0,
            stdout=self._ytdlp_stdout(["2026-10-01", self.TO, "2026-10-20"]),
            stderr="",
        )

        def slow_first_search(*_args, **_kwargs):
            if not started.is_set():
                started.set()
                self.assertTrue(release.wait(timeout=10), "first search was not released")
            return result

        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", side_effect=slow_first_search), \
             ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                youtube_yt.search_youtube, "Ghostty terminal", self.FROM, "2026-10-01",
                freshness_mode="evergreen_ok",
            )
            try:
                self.assertTrue(started.wait(timeout=5), "first search did not start")
                second = pool.submit(
                    youtube_yt.search_youtube, "Ghostty terminal", self.FROM, self.TO,
                    freshness_mode="evergreen_ok",
                )
                later = second.result(timeout=5)
            finally:
                release.set()
            earlier = first.result(timeout=5)

        self.assertEqual({i["video_id"] for i in earlier["items"]}, {"v0"})
        self.assertEqual({i["video_id"] for i in later["items"]}, {"v0", "v1"})

    def test_search_and_transcribe_threads_freshness_mode(self):
        from lib.subproc import SubprocResult
        result = SubprocResult(
            returncode=0, stdout=self._ytdlp_stdout(["2017-03-01", "2020-05-05"]), stderr="",
        )
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout", return_value=result), \
             mock.patch.object(youtube_yt, "fetch_transcripts_parallel", return_value={}):
            recent = youtube_yt.search_and_transcribe(
                "Ghostty terminal", self.FROM, self.TO, freshness_mode="balanced_recent",
            )
            youtube_yt.reset_search_cache()
            evergreen = youtube_yt.search_and_transcribe(
                "Ghostty terminal", self.FROM, self.TO, freshness_mode="evergreen_ok",
            )
        self.assertEqual(recent["items"], [])
        self.assertEqual({i["video_id"] for i in evergreen["items"]}, {"v0", "v1"})

    def _sc_search(self, dates, freshness_mode):
        raw = [
            {"id": f"s{i}", "title": f"Ghostty video {i}", "views": 100 + i, "upload_date": d}
            for i, d in enumerate(dates)
        ]
        with mock.patch.object(youtube_yt, "_sc_youtube_search", return_value=raw), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript", return_value="transcript"):
            return youtube_yt.search_youtube_sc(
                "Ghostty terminal", self.FROM, self.TO, token="dummy-key",
                freshness_mode=freshness_mode,
            )

    def test_sc_balanced_recent_with_no_in_range_videos_keeps_nothing(self):
        out = self._sc_search(["2017-03-01", "2020-05-05"], "balanced_recent")
        self.assertEqual(out["items"], [])

    def test_sc_strict_recent_keeps_only_in_range_videos(self):
        out = self._sc_search(["2026-10-01", "2017-03-01"], "strict_recent")
        self.assertEqual([i["video_id"] for i in out["items"]], ["s0"])

    def test_sc_evergreen_ok_still_keeps_older_videos(self):
        out = self._sc_search(["2017-03-01", "2020-05-05"], "evergreen_ok")
        self.assertEqual({i["video_id"] for i in out["items"]}, {"s0", "s1"})

    def test_sc_unknown_mode_keeps_todays_soft_fallback(self):
        out = self._sc_search(["2017-03-01", "2020-05-05"], None)
        self.assertEqual({i["video_id"] for i in out["items"]}, {"s0", "s1"})

    def test_ytdlp_drops_videos_published_after_window_end(self):
        # --as-of window: videos uploaded after TO are neither in range nor a fallback.
        dates = ["2026-10-20", "2026-11-01", "2026-12-01", "2026-10-01", "2017-03-01", self.TO]
        out = self._search(dates, "evergreen_ok")
        self.assertEqual({i["video_id"] for i in out["items"]}, {"v3", "v4", "v5"})

    def test_sc_drops_videos_published_after_window_end(self):
        out = self._sc_search(
            ["2026-10-20", "2026-11-01", "2026-12-01", "2017-03-01", self.TO], "evergreen_ok",
        )
        self.assertEqual({i["video_id"] for i in out["items"]}, {"s3", "s4"})

    def test_sc_search_reads_documented_response_shape(self):
        # Shape of a /v1/youtube/search video per docs.scrapecreators.com:
        # camelCase counts/dates and `channel` as an object.
        def video(vid, published, views):
            return {
                "type": "video",
                "id": vid,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "title": f"Ghostty terminal review {vid}",
                "thumbnail": "https://i.ytimg.com/vi/x/hqdefault.jpg",
                "channel": {
                    "id": "UCx", "title": "Terminal Weekly",
                    "handle": "@terminalweekly", "thumbnail": "https://yt3.ggpht.com/x",
                },
                "viewCountText": f"{views:,} views",
                "viewCountInt": views,
                "publishedTimeText": "3 weeks ago",
                "publishedTime": published,
                "lengthText": "4:14",
                "lengthSeconds": 254,
            }

        raw = [
            video("in1", "2026-09-20T17:08:46.499Z", 14860),
            video("in2", "2026-10-05T09:00:00.000Z", 462705),
            video("old", "2017-03-01T12:00:00.000Z", 999999),
        ]
        with mock.patch.object(youtube_yt, "_sc_youtube_search", return_value=raw), \
             mock.patch.object(youtube_yt, "_sc_fetch_transcript", return_value="transcript"):
            out = youtube_yt.search_youtube_sc(
                "Ghostty terminal", self.FROM, self.TO, token="dummy-key",
                freshness_mode="balanced_recent",
            )

        items = out["items"]
        self.assertEqual([i["video_id"] for i in items], ["in2", "in1"])
        by_id = {i["video_id"]: i for i in items}
        self.assertEqual(by_id["in1"]["date"], "2026-09-20")
        self.assertEqual(by_id["in2"]["engagement"]["views"], 462705)
        self.assertEqual(by_id["in1"]["channel_name"], "Terminal Weekly")
        self.assertEqual(by_id["in1"]["duration"], 254)


class TestYtdlpMetadataOnlyFlags(unittest.TestCase):
    """yt-dlp calls never download media, so format errors must not fail them,
    and search must not expand a channel card into every upload."""

    def setUp(self):
        youtube_yt.reset_search_cache()
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("LAST30DAYS_YOUTUBE_SSH_HOST", None)

    def tearDown(self):
        self._env.stop()
        youtube_yt.reset_search_cache()

    def _result(self, stdout=""):
        from lib.subproc import SubprocResult
        return SubprocResult(returncode=0, stdout=stdout, stderr="")

    def _assert_search_flags(self, cmd):
        self.assertIn("--ignore-no-formats-error", cmd)
        idx = cmd.index("--compat-options")
        self.assertEqual(cmd[idx + 1], "playlist-match-filter")
        idx = cmd.index("--match-filters")
        self.assertEqual(cmd[idx + 1], "ie_key!=?YoutubeTab")

    def test_ytsearch_ignores_format_errors_and_skips_channels(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=self._result()) as run_mock:
            youtube_yt.search_youtube("openai", "2026-02-01", "2026-03-01")
        self._assert_search_flags(run_mock.call_args_list[0].args[0])

    def test_upload_date_search_ignores_format_errors_and_skips_channels(self):
        with mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=self._result()) as run_mock:
            youtube_yt._search_recent_uploads("openai", 8, "EgIIBA%3D%3D", 30)
        self._assert_search_flags(run_mock.call_args.args[0])

    def test_transcript_ignores_format_errors(self):
        with tempfile.TemporaryDirectory() as temp_dir, \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=self._result()) as run_mock:
            _write_transcript_fixture(temp_dir)
            youtube_yt._fetch_transcript_ytdlp("abc123", temp_dir)
        self.assertIn("--ignore-no-formats-error", run_mock.call_args_list[0].args[0])

    def test_ssh_transcript_ignores_format_errors(self):
        with mock.patch.object(youtube_yt, "_run_ytdlp",
                               return_value=self._result("WEBVTT\n")) as run_mock:
            youtube_yt._fetch_transcript_ytdlp_via_ssh("abc123", "macmini")
        self.assertIn("--ignore-no-formats-error", run_mock.call_args.args[0][-1])

    def test_comments_ignore_format_errors(self):
        with mock.patch.object(youtube_yt, "is_ytdlp_installed", return_value=True), \
             mock.patch.object(youtube_yt.subproc, "run_with_timeout",
                               return_value=self._result("{}")) as run_mock:
            youtube_yt._ytdlp_comments_result("abc123")
        self.assertIn("--ignore-no-formats-error", run_mock.call_args.args[0])


class TestYouTubeBlockDetection(unittest.TestCase):
    def test_timeouts_do_not_trip_youtube_block(self):
        block = youtube_yt._YouTubeBlock()
        for detail in ("timed out after 30s", "Search timed out after 45s", "Read timed out"):
            self.assertFalse(youtube_yt._is_youtube_bot_or_rate_limit(detail), detail)
            block.note(detail)
        self.assertFalse(block.tripped)

        block.note("HTTP Error 429: Too Many Requests")
        self.assertTrue(block.tripped)


if __name__ == "__main__":
    unittest.main()
