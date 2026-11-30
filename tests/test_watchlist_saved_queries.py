"""Watchlist failures from invalid saved queries do not start research."""

import pytest

import store
import watchlist


@pytest.mark.parametrize("saved", ['"mistaken string"', '[0]', '[""]', '[" valid ",""]'])
def test_invalid_saved_queries_fail_without_starting_research(tmp_path, monkeypatch, saved):
    with store.scoped_db(tmp_path / "research.db"):
        topic = store.add_topic("Watched topic")
        topic["search_queries"] = saved
        calls = []

        def subprocess_run(*args, **kwargs):
            calls.append(args)
            return watchlist.subprocess.CompletedProcess([], 1, "", "offline")

        monkeypatch.setattr(watchlist.subprocess, "run", subprocess_run)
        result = watchlist._run_topic(topic)

        assert result["status"] == "failed"
        assert not calls
        assert "saved search queries" in result["error"].lower()
        assert store.list_topics()[0]["last_status"] == "failed"
