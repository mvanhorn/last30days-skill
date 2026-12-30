"""Deleted topics still contribute their recorded cost to store stats."""

from datetime import datetime, timedelta, timezone

import store


def test_weekly_cost_includes_recent_removed_runs(tmp_path):
    with store.scoped_db(tmp_path / "research.db"):
        kept = store.add_topic("Current")
        store.record_run(kept["id"], token_cost=0.25)
        removed = store.add_topic("Expired watch")
        store.record_run(removed["id"], token_cost=1.25)
        old = store.record_run(removed["id"], token_cost=4.0)
        old_date = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
        conn = store._connect()
        try:
            with conn:
                conn.execute("UPDATE research_runs SET run_date = ? WHERE id = ?", (old_date, old))
        finally:
            conn.close()
        assert store.remove_topic("Expired watch")

        stats = store.get_stats()
        assert stats["runs_7d"] == 1
        assert stats["cost_7d"] == 1.5
