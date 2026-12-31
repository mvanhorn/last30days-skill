import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import briefing
import store

# Frozen clock for UTC-window regression tests: local wall clock is one
# calendar day ahead of UTC (east of UTC just after local midnight, UTC+8).
_FROZEN_LOCAL_NOW = datetime(2026, 12, 23, 0, 30)
_FROZEN_UTC_NOW = datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    """datetime whose now() reports the frozen local wall clock / UTC instant."""

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return _FROZEN_LOCAL_NOW
        return _FROZEN_UTC_NOW.astimezone(tz)


class BriefingV3Tests(unittest.TestCase):
    def test_show_briefing_skips_unreadable_daily_archive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            directory = Path(tmpdir)
            saved_date = "2026-12-01"
            daily = directory / f"{saved_date}.json"
            weekly = directory / f"{saved_date}-weekly.json"
            expected = {"status": "ok", "type": "weekly", "topics": []}
            weekly.write_text(json.dumps(expected), encoding="utf-8")
            with mock.patch.object(briefing, "BRIEFS_DIR", directory):
                for invalid in (b'{"unfinished":', b"\xff", b"[]"):
                    with self.subTest(invalid=invalid):
                        daily.write_bytes(invalid)
                        self.assertEqual(briefing.show_briefing(saved_date), expected)

                daily.write_text('{"status": "ok", "topics": []}', encoding="utf-8")
                self.assertEqual(briefing.show_briefing(saved_date), {"status": "ok", "topics": []})

    def test_generate_daily_uses_utc_for_last_run(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "research.db"
            briefs_dir = Path(tmpdir) / "briefs"
            old_db_override = store._db_override
            old_briefs_dir = briefing.BRIEFS_DIR
            try:
                store._db_override = db_path
                briefing.BRIEFS_DIR = briefs_dir
                topic = store.add_topic("test topic")
                store.record_run(topic["id"], source_mode="v3", status="completed")
                result = briefing.generate_daily()
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["topics"][0]["name"], "test topic")
                self.assertIsNotNone(result["topics"][0]["hours_ago"])
                self.assertGreaterEqual(result["topics"][0]["hours_ago"], 0.0)
            finally:
                store._db_override = old_db_override
                briefing.BRIEFS_DIR = old_briefs_dir

    def test_generate_daily_window_uses_utc_calendar_when_local_day_is_ahead(self):
        """The default since window must follow the UTC calendar, not the local one.

        first_seen is stored UTC (store schema datetime('now')) and compared
        lexicographically. With local 2026-12-23 00:30 and UTC 2026-12-22 16:30,
        a finding first seen 2026-12-21 10:00 UTC sits inside the UTC 24h window
        (since 2026-12-21) but outside a local window (since 2026-12-22), which
        silently dropped it.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "research.db"
            briefs_dir = Path(tmpdir) / "briefs"
            old_db_override = store._db_override
            old_briefs_dir = briefing.BRIEFS_DIR
            try:
                store._db_override = db_path
                briefing.BRIEFS_DIR = briefs_dir
                topic = store.add_topic("test topic")
                run_id = store.record_run(
                    topic["id"], source_mode="v3", status="completed"
                )
                conn = store._connect()
                try:
                    conn.execute(
                        """INSERT INTO findings
                           (run_id, topic_id, source, source_url,
                            source_title, content, engagement_score, first_seen)
                           VALUES (?, ?, 'reddit', ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            topic["id"],
                            "https://example.com/utc-window",
                            "utc-window finding",
                            "utc window finding body",
                            1.0,
                            "2026-12-21 10:00:00",
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()

                with mock.patch.object(briefing, "datetime", _FrozenDatetime):
                    result = briefing.generate_daily()

                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["since"], "2026-12-21")
                self.assertEqual(result["topics"][0]["new_count"], 1)
            finally:
                store._db_override = old_db_override
                briefing.BRIEFS_DIR = old_briefs_dir

    def test_generate_weekly_ranks_top_findings_by_engagement(self):
        """Weekly digest top_findings must be the highest-engagement items, not
        the most recent. get_new_findings returns first_seen DESC, so without an
        explicit engagement sort the digest headlines recent low-engagement noise."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "research.db"
            briefs_dir = Path(tmpdir) / "briefs"
            old_db_override = store._db_override
            old_briefs_dir = briefing.BRIEFS_DIR
            try:
                store._db_override = db_path
                briefing.BRIEFS_DIR = briefs_dir
                topic = store.add_topic("test topic")
                run_id = store.record_run(
                    topic["id"], source_mode="v3", status="completed"
                )

                now = datetime.now(timezone.utc)
                # Finding i: i days ago, engagement i. The most recent (i=0) has
                # the lowest engagement, so a recency sort and an engagement sort
                # disagree on the top 5.
                conn = store._connect()
                try:
                    for i in range(6):
                        first_seen = (now - timedelta(days=i, hours=1)).strftime(
                            "%Y-%m-%d %H:%M:%S"
                        )
                        conn.execute(
                            """INSERT INTO findings
                               (run_id, topic_id, source, source_url,
                                source_title, engagement_score, first_seen)
                               VALUES (?, ?, 'reddit', ?, ?, ?, ?)""",
                            (
                                run_id,
                                topic["id"],
                                f"https://example.com/{i}",
                                f"finding-{i}",
                                float(i),
                                first_seen,
                            ),
                        )
                    conn.commit()
                finally:
                    conn.close()

                result = briefing.generate_weekly()
                top = result["topics"][0]["top_findings"]
                scores = [f["engagement_score"] for f in top]

                self.assertEqual(len(top), 5)
                self.assertEqual(scores, [5.0, 4.0, 3.0, 2.0, 1.0])
                # The most-recent, lowest-engagement finding is dropped, not kept.
                self.assertNotIn(0.0, scores)
            finally:
                store._db_override = old_db_override
                briefing.BRIEFS_DIR = old_briefs_dir

    def test_generate_weekly_window_uses_utc_calendar_when_local_day_is_ahead(self):
        """Weekly window bounds must follow the UTC calendar, not the local one.

        With local 2026-12-23 00:30 and UTC 2026-12-22 16:30, week_of must be
        2026-12-16 (UTC), not the local 2026-12-17, so a finding first seen
        2026-12-16 10:00 UTC counts in this_week instead of landing in
        last_week.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "research.db"
            briefs_dir = Path(tmpdir) / "briefs"
            old_db_override = store._db_override
            old_briefs_dir = briefing.BRIEFS_DIR
            try:
                store._db_override = db_path
                briefing.BRIEFS_DIR = briefs_dir
                topic = store.add_topic("test topic")
                run_id = store.record_run(
                    topic["id"], source_mode="v3", status="completed"
                )
                conn = store._connect()
                try:
                    conn.execute(
                        """INSERT INTO findings
                           (run_id, topic_id, source, source_url,
                            source_title, engagement_score, first_seen)
                           VALUES (?, ?, 'reddit', ?, ?, ?, ?)""",
                        (
                            run_id,
                            topic["id"],
                            "https://example.com/utc-week",
                            "utc-week finding",
                            1.0,
                            "2026-12-16 10:00:00",
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()

                with mock.patch.object(briefing, "datetime", _FrozenDatetime):
                    result = briefing.generate_weekly()

                self.assertEqual(result["week_of"], "2026-12-16")
                self.assertEqual(result["topics"][0]["this_week_count"], 1)
                self.assertEqual(result["topics"][0]["last_week_count"], 0)
            finally:
                store._db_override = old_db_override
                briefing.BRIEFS_DIR = old_briefs_dir

    def test_generate_weekly_compares_two_equal_weeks(self):
        """A topic with one run a week and steady results must show no change.

        The digest is made at 08:15 UTC on the last of three Mondays. The two
        earlier runs were stored later in the day, as after a slower run, and
        still belong to the weeks before.
        """
        now = datetime(2026, 12, 21, 8, 15, tzinfo=timezone.utc)

        class Monday(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)

        with tempfile.TemporaryDirectory() as tmpdir:
            old_briefs_dir = briefing.BRIEFS_DIR
            try:
                briefing.BRIEFS_DIR = Path(tmpdir) / "briefs"
                with store.scoped_db(Path(tmpdir) / "research.db"):
                    topic = store.add_topic("test topic")
                    conn = store._connect()
                    try:
                        conn.executemany(
                            """INSERT INTO findings
                               (topic_id, source, source_url, engagement_score, first_seen)
                               VALUES (?, 'reddit', ?, 10.0, ?)""",
                            [
                                (topic["id"], f"https://example.com/{seen}", seen)
                                for seen in (
                                    "2026-12-07 08:20:00",
                                    "2026-12-14 08:20:00",
                                    "2026-12-21 08:05:00",
                                )
                            ],
                        )
                        conn.commit()
                    finally:
                        conn.close()

                    with mock.patch.object(briefing, "datetime", Monday):
                        result = briefing.generate_weekly()
            finally:
                briefing.BRIEFS_DIR = old_briefs_dir

        digest = result["topics"][0]
        self.assertEqual(digest["this_week_count"], 1)
        self.assertEqual(digest["last_week_count"], 1)
        self.assertEqual(digest["engagement_change_pct"], 0)
        self.assertEqual(result["week_of"], "2026-12-15")

    def test_save_briefing_uses_utf8_encoding(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            old_briefs_dir = briefing.BRIEFS_DIR
            try:
                briefing.BRIEFS_DIR = Path(tmpdir) / "briefs"
                payload = {"status": "ok", "message": "emoji 💬 and accents café"}
                with mock.patch(
                    "briefing.write_private_text", wraps=briefing.write_private_text
                ) as write:
                    briefing._save_briefing(payload)

                write.assert_called_once()
                self.assertEqual("utf-8", write.call_args.kwargs["encoding"])
                path = next(briefing.BRIEFS_DIR.glob("*.json"))
                self.assertEqual(payload, json.loads(path.read_text(encoding="utf-8")))
            finally:
                briefing.BRIEFS_DIR = old_briefs_dir

if __name__ == "__main__":
    unittest.main()
