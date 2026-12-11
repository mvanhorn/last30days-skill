"""Watchlist status remains accurate for multiple runs in one second."""

import store


def test_watchlist_reports_latest_status_when_timestamps_tie(tmp_path):
    with store.scoped_db(tmp_path / "research.db"):
        topic = store.add_topic("Rerunnable topic")
        first = store.record_run(topic["id"], status="failed")
        latest = store.record_run(topic["id"], status="completed")
        conn = store._connect()
        try:
            with conn:
                conn.execute(
                    "UPDATE research_runs SET created_at = ?, run_date = ? WHERE id IN (?, ?)",
                    ("2026-10-01 08:00:00", "2026-10-01 08:00:00", first, latest),
                )
        finally:
            conn.close()

        assert store.list_topics()[0]["last_status"] == "completed"
