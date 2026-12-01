"""Badge-line topic round-trip: topics containing "·" must not be truncated.

``render._render_badge`` joins the topic, window and version with the same
" · " separator it splits on, so a topic that itself contains " · " (e.g.
"US · China trade") previously came back as just "US" with the rest of the
topic swallowed, mislabeling saved reports and finished briefs in the library.
"""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "skills" / "last30days" / "scripts"))

from lib import brief_capture, library, render  # noqa: E402

WINDOW = ("2026-11-01", "2026-12-01")


class BadgeTopicRoundTripTests(unittest.TestCase):
    def test_topic_without_separator_is_unchanged(self):
        badge = render._render_badge("AI agents", *WINDOW)[0]
        self.assertEqual(
            library._parse_badge_line(badge), ("AI agents", date(2026, 12, 1))
        )

    def test_topic_containing_separator_round_trips(self):
        for topic in (
            "US · China trade",
            "AI · agents · 2026 outlook",
            "rust · tokio",
        ):
            with self.subTest(topic=topic):
                badge = render._render_badge(topic, *WINDOW)[0]
                self.assertEqual(
                    library._parse_badge_line(badge), (topic, date(2026, 12, 1))
                )

    def test_badge_without_topic_still_parses_window(self):
        self.assertEqual(
            library._parse_badge_line("🌐 last30days · Nov 1 to Dec 1, 2026 · v4.8.1"),
            ("", date(2026, 12, 1)),
        )

    def test_badge_without_window_keeps_topic(self):
        self.assertEqual(
            library._parse_badge_line("🌐 last30days · rust · v4.8.1"),
            ("rust", None),
        )

    def test_trailing_depth_segment_is_not_topic(self):
        self.assertEqual(
            library._parse_badge_line(
                "🌐 last30days · US · China trade · Nov 1 to Dec 1, 2026 · v4.8.1 · cached"
            ),
            ("US · China trade", date(2026, 12, 1)),
        )

    def test_synced_badge_still_reports_no_topic(self):
        self.assertEqual(
            library._parse_badge_line("🌐 last30days · synced 2026-12-01"),
            ("", date(2026, 12, 1)),
        )

    def test_brief_capture_keeps_full_topic_and_slug(self):
        badge = render._render_badge("US · China trade", *WINDOW)[0]
        topic, slug, published, version = brief_capture.parse_badge_metadata(
            badge, "Body without a raw footer.", fallback_date=date(2026, 6, 1)
        )
        self.assertEqual(topic, "US · China trade")
        self.assertEqual(slug, "us-china-trade")
        self.assertEqual(published, date(2026, 12, 1))
        self.assertEqual(version, render._skill_version())


if __name__ == "__main__":
    unittest.main()
