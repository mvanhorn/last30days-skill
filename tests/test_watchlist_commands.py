"""Tests for watchlist.py command functions."""

import json
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import last30days as cli
import store
import watchlist
from lib import schema

@pytest.fixture


def temp_db(tmp_path):
    """Create a temporary database for testing."""
    db_path = tmp_path / "test_watchlist.db"

    # Override the database path
    original_override = store._db_override
    store._db_override = db_path

    # Initialize fresh database
    store.init_db()

    yield db_path

    # Cleanup
    store._db_override = original_override
    if db_path.exists():
        db_path.unlink()

# === Tests for cmd_add() ===


def test_cmd_add_basic(temp_db, capsys):
    """Test adding a topic with default schedule."""
    args = Mock()
    args.topic = "Test Topic"
    args.weekly = False
    args.schedule = None
    args.queries = None
    
    watchlist.cmd_add(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["action"] == "added"
    assert output["topic"] == "Test Topic"
    assert "daily" in output["schedule"]


def test_cmd_add_with_custom_schedule(temp_db, capsys):
    """Test adding a topic with custom schedule."""
    args = Mock()
    args.topic = "Test Topic"
    args.weekly = False
    args.schedule = "0 12 * * *"
    args.queries = None
    
    watchlist.cmd_add(args)
    
    # Verify in database
    topic = store.get_topic("Test Topic")
    assert topic["schedule"] == "0 12 * * *"


def test_cmd_add_weekly(temp_db, capsys):
    """Test adding a topic with weekly schedule."""
    args = Mock()
    args.topic = "Test Topic"
    args.weekly = True
    args.schedule = None
    args.queries = None
    
    watchlist.cmd_add(args)
    
    # Verify weekly schedule
    topic = store.get_topic("Test Topic")
    assert topic["schedule"] == "0 8 * * 1"  # Monday 8am


def test_cmd_add_with_search_queries(temp_db, capsys):
    """Test adding a topic with custom search queries."""
    args = Mock()
    args.topic = "Test Topic"
    args.weekly = False
    args.schedule = None
    args.queries = "query1, query2, query3"
    
    watchlist.cmd_add(args)
    
    # Verify queries stored
    topic = store.get_topic("Test Topic")
    queries = json.loads(topic["search_queries"])
    assert queries == ["query1", "query2", "query3"]

# === Tests for cmd_remove() ===


def test_cmd_remove_existing_topic(temp_db, capsys):
    """Test removing an existing topic."""
    # Add a topic first
    store.add_topic("Test Topic")
    
    args = Mock()
    args.topic = "Test Topic"
    
    watchlist.cmd_remove(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["action"] == "removed"
    assert output["topic"] == "Test Topic"


def test_cmd_remove_nonexistent_topic(temp_db, capsys):
    """Test removing a topic that doesn't exist."""
    args = Mock()
    args.topic = "Nonexistent Topic"
    
    watchlist.cmd_remove(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["action"] == "not_found"
    assert output["topic"] == "Nonexistent Topic"

# === Tests for cmd_list() ===


def test_cmd_list_empty(temp_db, capsys):
    """Test listing when no topics exist."""
    args = Mock()
    
    watchlist.cmd_list(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["topics"] == []
    assert output["budget_used"] == 0.0
    assert output["budget_limit"] == 5.0


def test_cmd_list_with_topics(temp_db, capsys):
    """Test listing with multiple topics."""
    # Add topics
    store.add_topic("Topic 1")
    store.add_topic("Topic 2")
    store.add_topic("Topic 3")
    
    args = Mock()
    
    watchlist.cmd_list(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert len(output["topics"]) == 3
    topic_names = {t["name"] for t in output["topics"]}
    assert topic_names == {"Topic 1", "Topic 2", "Topic 3"}

# === Tests for cmd_delta() ===


def test_cmd_delta_outputs_topic_delta(temp_db, capsys):
    """Test printing the latest watchlist delta as JSON."""
    topic = store.add_topic("Test Topic")
    previous_run_id = store.record_run(topic["id"], source_mode="v3", status="completed")
    store.store_findings(previous_run_id, topic["id"], [
        {
            "source": "reddit",
            "source_url": "https://reddit.com/continued",
            "source_title": "Continued",
            "content": "Still present",
        }
    ])
    current_run_id = store.record_run(topic["id"], source_mode="v3", status="completed")
    store.store_findings(current_run_id, topic["id"], [
        {
            "source": "reddit",
            "source_url": "https://reddit.com/continued",
            "source_title": "Continued",
            "content": "Still present",
        },
        {
            "source": "github",
            "source_url": "https://github.com/example/new",
            "source_title": "New",
            "content": "New this run",
        },
    ])

    args = Mock()
    args.topic = "Test Topic"

    watchlist.cmd_delta(args)

    captured = capsys.readouterr()
    output = json.loads(captured.out)

    assert output["topic"] == "Test Topic"
    assert output["status"] == "ok"
    assert output["current_run_id"] == current_run_id
    assert output["previous_run_id"] == previous_run_id
    assert output["new"] == 1
    assert output["continued"] == 1


def test_cmd_delta_unknown_topic_exits(temp_db):
    """Test delta for an unknown topic exits with an error."""
    args = Mock()
    args.topic = "Missing Topic"

    with pytest.raises(SystemExit):
        watchlist.cmd_delta(args)

# === Tests for cmd_config() ===


def test_cmd_config_delivery(temp_db, capsys):
    """Test configuring delivery channel."""
    args = Mock()
    args.key = "delivery"
    args.value = "https://hooks.slack.com/services/TEST"
    
    watchlist.cmd_config(args)
    
    # Verify setting stored
    channel = store.get_setting("delivery_channel")
    assert channel == "https://hooks.slack.com/services/TEST"
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["action"] == "config"
    assert output["key"] == "delivery_channel"
    assert output["configured"] is True
    assert args.value not in captured.out


def test_cmd_config_delivery_rejects_non_https(temp_db):
    """A non-https delivery channel is rejected at write time, not stored."""
    args = Mock()
    args.key = "delivery"
    args.value = "http://evil.example/hooks.slack.com"

    with pytest.raises(SystemExit) as failure:
        watchlist.cmd_config(args)

    assert args.value not in str(failure.value)
    assert not store.get_setting("delivery_channel")


def test_cmd_config_budget(temp_db, capsys):
    """Test configuring daily budget."""
    args = Mock()
    args.key = "budget"
    args.value = 10.0
    
    watchlist.cmd_config(args)
    
    # Verify setting stored
    budget = store.get_setting("daily_budget")
    assert budget == "10.0"


def test_cmd_config_unknown_key(temp_db):
    """Test that unknown config key raises error."""
    args = Mock()
    args.key = "unknown_key"
    args.value = "value"
    
    with pytest.raises(SystemExit):
        watchlist.cmd_config(args)

# === Tests for _run_topic() ===

@pytest.mark.parametrize(
    ("name", "queries"),
    [
        pytest.param("search trends", None, id="ordinary"),
        pytest.param("setup", None, id="reserved"),
        pytest.param("option names", ["--quick"], id="option-shaped-query"),
    ],
)
def test_run_topic_passes_literal_research_topic(temp_db, name, queries):
    topic = store.add_topic(name, search_queries=queries)
    expected_topic = queries[0] if queries else name
    with patch(
        "watchlist.subprocess.run",
        autospec=True,
        return_value=subprocess.CompletedProcess([], 1, "", "offline"),
    ) as run:
        watchlist._run_topic(topic)

    run.assert_called_once()
    argv = run.call_args.args[0]
    parsed, extra = cli.build_parser().parse_known_args(argv[2:])
    assert parsed.topic == [expected_topic]
    assert parsed.research_only is True
    assert argv[-2:] == ["--", expected_topic]
    assert not extra
    assert parsed.emit == "json"
    assert parsed.json_profile == "raw"
    assert parsed.quick is True
    assert parsed.lookback_days == 90
    assert parsed.no_browser_cookies is True
    assert run.call_args.kwargs["env"]["LAST30DAYS_STORE"] == "0"


@patch('watchlist.subprocess.run')


def test_run_topic_success(mock_subprocess, temp_db):
    """Test successful topic run."""
    topic = store.add_topic("Test Topic")
    
    # Mock successful subprocess call
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = json.dumps({
        "topic": "Test Topic",
        "range_from": "2026-01-01",
        "range_to": "2026-04-03",
        "generated_at": "2026-04-03T00:00:00Z",
        "provider_runtime": {
            "reasoning_provider": "gemini",
            "planner_model": "gemini-2.0-flash-exp",
            "rerank_model": "gemini-2.0-flash-exp",
        },
        "query_plan": {
            "intent": "test",
            "freshness_mode": "recent",
            "cluster_mode": "standard",
            "raw_topic": "test",
            "subqueries": [],
            "source_weights": {},
        },
        "clusters": [],
        "ranked_candidates": [
            {
                "candidate_id": "c-r1",
                "item_id": "R1",
                "source": "reddit",
                "title": "Test",
                "url": "https://reddit.com/1",
                "snippet": "Snippet",
                "subquery_labels": ["primary"],
                "native_ranks": {"reddit": 1},
                "local_relevance": 0.8,
                "freshness": 100,
                "engagement": 50.0,
                "source_quality": 0.8,
                "rrf_score": 1.0,
                "final_score": 0.8,
                "explanation": "Snippet",
                "source_items": [
                    {
                        "item_id": "R1",
                        "source": "reddit",
                        "title": "Test",
                        "body": "Content",
                        "url": "https://reddit.com/1",
                        "author": "user",
                        "engagement_score": 50.0,
                        "local_relevance": 0.8,
                        "snippet": "Snippet",
                    }
                ],
            }
        ],
        "items_by_source": {
            "reddit": [
                {
                    "item_id": "R1",
                    "source": "reddit",
                    "title": "Test",
                    "body": "Content",
                    "url": "https://reddit.com/1",
                    "author": "user",
                    "engagement_score": 50.0,
                    "local_relevance": 0.8,
                    "snippet": "Snippet",
                }
            ],
        },
        "errors_by_source": {},
        "warnings": [],
    })
    mock_subprocess.return_value = mock_result
    
    result = watchlist._run_topic(topic)
    
    assert result["status"] == "completed"
    assert result["new"] == 1
    assert result["topic"] == "Test Topic"
    argv = mock_subprocess.call_args.args[0]
    assert "--emit=json" in argv
    assert "--json-profile=raw" in argv

@patch('watchlist.subprocess.run')


def test_run_topic_failure(mock_subprocess, temp_db):
    """Test topic run failure."""
    topic = store.add_topic("Test Topic")
    
    # Mock failed subprocess call
    mock_result = Mock()
    mock_result.returncode = 1
    mock_result.stderr = "Error message"
    mock_subprocess.return_value = mock_result
    
    result = watchlist._run_topic(topic)
    
    assert result["status"] == "failed"
    assert "Error message" in result["error"]


def test_run_topic_failure_keeps_the_end_of_stderr(temp_db, monkeypatch):
    """The child prints its banner and planner notice first; the cause comes last."""
    topic = store.add_topic("Test Topic")
    stderr = (
        "/last30days · researching: Test Topic\n"
        + "[Planner] No --plan passed. " + "x" * 500 + "\n"
        + "Traceback (most recent call last):\n"
        + "RuntimeError: synthetic child crash\n"
    )
    monkeypatch.setattr(
        watchlist.subprocess, "run",
        Mock(return_value=subprocess.CompletedProcess([], 1, "", stderr)),
    )

    result = watchlist._run_topic(topic)

    assert result["status"] == "failed"
    assert "RuntimeError: synthetic child crash" in result["error"]
    conn = store._connect()
    try:
        (stored,) = conn.execute(
            "SELECT error_message FROM research_runs WHERE topic_id = ?", (topic["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert "RuntimeError: synthetic child crash" in stored

@patch('watchlist.subprocess.run')


def test_run_topic_timeout(mock_subprocess, temp_db):
    """Test topic run timeout."""
    topic = store.add_topic("Test Topic")
    
    # Mock timeout
    mock_subprocess.side_effect = subprocess.TimeoutExpired("cmd", 300)
    
    result = watchlist._run_topic(topic)
    
    assert result["status"] == "failed"
    assert result["error"] == "timeout"


def test_run_all_continues_after_subprocess_launch_failure(temp_db, monkeypatch, capsys):
    store.add_topic("A")
    store.add_topic("B")
    report = {
        "topic": "B",
        "range_from": "2026-11-01",
        "range_to": "2026-12-01",
        "generated_at": "2026-12-01T12:00:00Z",
        "provider_runtime": {
            "reasoning_provider": "mock", "planner_model": "mock", "rerank_model": "mock",
        },
        "query_plan": {
            "intent": "test", "freshness_mode": "recent",
            "cluster_mode": "standard", "raw_topic": "B",
        },
    }
    run = Mock(side_effect=[
        FileNotFoundError("synthetic launch failure"),
        subprocess.CompletedProcess([], 0, json.dumps(report), ""),
    ])
    monkeypatch.setattr(watchlist.subprocess, "run", run)

    watchlist.cmd_run_all(Mock())

    results = json.loads(capsys.readouterr().out)["results"]
    assert [(item["topic"], item["status"]) for item in results] == [
        ("A", "failed"), ("B", "completed"),
    ]
    assert [topic["last_status"] for topic in store.list_topics()] == ["failed", "completed"]
    assert store.get_daily_usage() == (0.0, 0)


def test_undecodable_child_output_leaves_failed_run_with_unknown_cost(temp_db, monkeypatch):
    topic = store.add_topic("A")
    run = Mock(side_effect=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte"))
    monkeypatch.setattr(watchlist.subprocess, "run", run)

    result = watchlist._run_topic(topic)

    assert result["status"] == "failed"
    assert "UnicodeDecodeError" in result["error"]
    assert store.list_topics()[0]["last_status"] == "failed"
    assert store.get_daily_usage() == (0.0, 1)

@patch('watchlist.subprocess.run')
@patch('watchlist._deliver_findings')


def test_run_topic_calls_delivery(mock_deliver, mock_subprocess, temp_db):
    """Test that successful run calls delivery."""
    topic = store.add_topic("Test Topic")
    
    # Mock successful subprocess call with findings
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = json.dumps({
        "topic": "Test Topic",
        "range_from": "2026-01-01",
        "range_to": "2026-04-03",
        "generated_at": "2026-04-03T00:00:00Z",
        "provider_runtime": {
            "reasoning_provider": "gemini",
            "planner_model": "gemini-2.0-flash-exp",
            "rerank_model": "gemini-2.0-flash-exp",
        },
        "query_plan": {
            "intent": "test",
            "freshness_mode": "recent",
            "cluster_mode": "standard",
            "raw_topic": "test",
            "subqueries": [],
            "source_weights": {},
        },
        "clusters": [],
        "ranked_candidates": [
            {
                "candidate_id": "c-r1",
                "item_id": "R1",
                "source": "reddit",
                "title": "Test",
                "url": "https://reddit.com/1",
                "snippet": "Snippet",
                "subquery_labels": ["primary"],
                "native_ranks": {"reddit": 1},
                "local_relevance": 0.8,
                "freshness": 100,
                "engagement": 50.0,
                "source_quality": 0.8,
                "rrf_score": 1.0,
                "final_score": 0.8,
                "explanation": "Snippet",
                "source_items": [
                    {
                        "item_id": "R1",
                        "source": "reddit",
                        "title": "Test",
                        "body": "Content",
                        "url": "https://reddit.com/1",
                        "author": "user",
                        "engagement_score": 50.0,
                        "local_relevance": 0.8,
                        "snippet": "Snippet",
                    }
                ],
            }
        ],
        "items_by_source": {
            "reddit": [
                {
                    "item_id": "R1",
                    "source": "reddit",
                    "title": "Test",
                    "body": "Content",
                    "url": "https://reddit.com/1",
                    "author": "user",
                    "engagement_score": 50.0,
                    "local_relevance": 0.8,
                    "snippet": "Snippet",
                }
            ],
        },
        "errors_by_source": {},
        "warnings": [],
    })
    mock_subprocess.return_value = mock_result
    
    watchlist._run_topic(topic)
    
    # Verify delivery was called
    assert mock_deliver.called
    call_args = mock_deliver.call_args[0]
    assert call_args[0] == "Test Topic"
    assert call_args[1]["new"] == 1

# === Tests for cmd_run_one() ===

@patch('watchlist._run_topic')


def test_cmd_run_one(mock_run, temp_db, capsys):
    """Test running a single topic."""
    topic = store.add_topic("Test Topic")
    
    mock_run.return_value = {
        "topic": "Test Topic",
        "status": "completed",
        "new": 5,
        "updated": 2,
        "duration": 60.0,
    }
    
    args = Mock()
    args.topic = "Test Topic"
    
    watchlist.cmd_run_one(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["status"] == "completed"
    assert output["new"] == 5


def test_cmd_run_one_nonexistent_topic(temp_db, capsys):
    """Test running a nonexistent topic."""
    args = Mock()
    args.topic = "Nonexistent Topic"
    
    with pytest.raises(SystemExit):
        watchlist.cmd_run_one(args)

# === Tests for cmd_run_all() ===

@patch('watchlist._run_topic')


def test_cmd_run_all_no_topics(mock_run, temp_db, capsys):
    """Test running all topics when none exist."""
    args = Mock()
    
    watchlist.cmd_run_all(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert "No enabled topics" in output["message"]

@patch('watchlist._run_topic')


def test_cmd_run_all_multiple_topics(mock_run, temp_db, capsys):
    """Test running multiple topics."""
    # Add topics
    store.add_topic("Topic 1")
    store.add_topic("Topic 2")
    
    mock_run.return_value = {
        "topic": "Test",
        "status": "completed",
        "new": 5,
        "updated": 2,
        "duration": 60.0,
    }
    
    args = Mock()
    
    watchlist.cmd_run_all(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    assert output["action"] == "run_all"
    assert len(output["results"]) == 2

@patch('watchlist._run_topic')
def test_cmd_run_all_respects_budget(mock_run, temp_db, capsys):
    """Test that run-all respects daily budget."""
    # Add topics
    first = store.add_topic("Topic 1")
    store.add_topic("Topic 2")
    store.add_topic("Topic 3")
    
    store.record_run(first["id"], token_cost=6.0)
    
    mock_run.return_value = {
        "topic": "Test",
        "status": "completed",
        "new": 5,
        "updated": 2,
        "duration": 60.0,
    }
    
    args = Mock()
    
    watchlist.cmd_run_all(args)
    
    # Verify output
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    
    # All topics should be skipped due to budget
    results = output["results"]
    skipped = [r for r in results if r["status"] == "skipped"]
    
    assert len(skipped) == 3  # All 3 topics skipped
    mock_run.assert_not_called()

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
