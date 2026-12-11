"""Tests for scripts/lib/fanout.run_competitor_fanout."""

from __future__ import annotations

import io
import threading
import unittest
from contextlib import redirect_stderr
from unittest import mock

from lib import fanout


def _fake_report(topic: str):
    """Build a lightweight Report stand-in. Tests only check identity."""
    class _R:
        pass

    r = _R()
    r.topic = topic
    return r


class FanoutOrchestratorTests(unittest.TestCase):
    def test_main_plus_two_competitors_all_succeed(self):
        def main_runner():
            return _fake_report("OpenAI")

        def comp_runner(entity):
            return _fake_report(entity)

        err = io.StringIO()
        with redirect_stderr(err):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=main_runner,
                competitors=["Anthropic", "xAI"],
                competitor_runner=comp_runner,
            )
        labels = [label for label, _ in results]
        self.assertEqual(labels, ["OpenAI", "Anthropic", "xAI"])
        self.assertEqual(results[0][1].topic, "OpenAI")
        self.assertEqual(results[1][1].topic, "Anthropic")

    def test_one_competitor_failure_degrades_gracefully(self):
        def main_runner():
            return _fake_report("OpenAI")

        def comp_runner(entity):
            if entity == "BrokenCo":
                raise RuntimeError("upstream offline")
            return _fake_report(entity)

        err = io.StringIO()
        with redirect_stderr(err):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=main_runner,
                competitors=["Anthropic", "BrokenCo", "xAI"],
                competitor_runner=comp_runner,
            )
        labels = [label for label, _ in results]
        self.assertEqual(labels, ["OpenAI", "Anthropic", "xAI"])
        self.assertIn("BrokenCo", err.getvalue())
        self.assertIn("upstream offline", err.getvalue())

    def test_main_topic_failure_leaves_only_competitors(self):
        def main_runner():
            raise RuntimeError("main exploded")

        def comp_runner(entity):
            return _fake_report(entity)

        err = io.StringIO()
        with redirect_stderr(err):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=main_runner,
                competitors=["Anthropic", "xAI"],
                competitor_runner=comp_runner,
            )
        labels = [label for label, _ in results]
        self.assertEqual(labels, ["Anthropic", "xAI"])
        self.assertIn("main exploded", err.getvalue())

    def test_empty_competitor_list_runs_only_main(self):
        def main_runner():
            return _fake_report("OpenAI")

        def comp_runner(_entity):
            raise AssertionError("should not be called when competitors=[]")

        err = io.StringIO()
        with redirect_stderr(err):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=main_runner,
                competitors=[],
                competitor_runner=comp_runner,
            )
        self.assertEqual([label for label, _ in results], ["OpenAI"])

    def test_fanout_clears_youtube_search_cache_before_parallel_work(self):
        """Comparison mode must not inherit a prior run's ytsearch cache."""
        from lib import youtube_yt

        stale_key = ("prior", 8, "2026-01-01")
        youtube_yt._search_cache[stale_key] = {"items": []}
        observed = {}
        barrier = threading.Barrier(2, timeout=3)

        def runner(topic):
            observed[topic] = stale_key in youtube_yt._search_cache
            barrier.wait()
            return _fake_report(topic)

        with mock.patch.object(
            youtube_yt, "reset_search_cache", wraps=youtube_yt.reset_search_cache
        ) as reset_mock, redirect_stderr(io.StringIO()):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=lambda: runner("OpenAI"),
                competitors=["Anthropic"],
                competitor_runner=runner,
            )
        reset_mock.assert_called_once_with()
        self.assertEqual(observed, {"OpenAI": False, "Anthropic": False})
        self.assertEqual([label for label, _ in results], ["OpenAI", "Anthropic"])
        self.assertNotIn(stale_key, youtube_yt._search_cache)

    def test_sub_runs_execute_in_parallel(self):
        """The main run and its two peers can all start before any of them finishes."""
        started = threading.Barrier(3, timeout=10)

        def runner(entity):
            started.wait()
            return _fake_report(entity)

        with redirect_stderr(io.StringIO()):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=lambda: runner("OpenAI"),
                competitors=["Anthropic", "xAI"],
                competitor_runner=runner,
            )
        self.assertEqual([label for label, _report in results], ["OpenAI", "Anthropic", "xAI"])

    def test_all_competitors_fail_leaves_main_only(self):
        def main_runner():
            return _fake_report("OpenAI")

        def comp_runner(_entity):
            raise RuntimeError("all offline")

        with redirect_stderr(io.StringIO()):
            results = fanout.run_competitor_fanout(
                main_topic="OpenAI",
                main_runner=main_runner,
                competitors=["A", "B", "C"],
                competitor_runner=comp_runner,
            )
        self.assertEqual([label for label, _ in results], ["OpenAI"])

if __name__ == "__main__":
    unittest.main()
