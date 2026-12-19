"""Run saved watchlist queries from current and legacy entries."""

from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

import store
import watchlist


@pytest.mark.parametrize("saved", ['"mistaken string"', '[0]', '["a\\u0000b"]'])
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


@pytest.mark.parametrize(("queries", "expected"), [
    ("SQLite,", "SQLite"),
    (", SQLite ,Postgres", "SQLite"),
    (" , ", "Watched topic"),
])
def test_legacy_comma_separated_queries_run_first_nonblank_term(tmp_path, queries, expected):
    with store.scoped_db(tmp_path / "research.db"):
        store.add_topic("Watched topic", search_queries=queries.split(","))
        topic = store.get_topic("Watched topic")
        with patch("watchlist.subprocess.run", return_value=CompletedProcess([], 1, "", "offline")) as run:
            watchlist._run_topic(topic)

        run.assert_called_once()
        assert run.call_args.args[0][-2:] == ["--", expected]
