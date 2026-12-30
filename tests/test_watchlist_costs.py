"""Exercise provider accounting through real child processes and SQLite."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from threading import Barrier, Event
from pathlib import Path
from types import SimpleNamespace

import pytest

import store
import watchlist
from lib import usage


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_db_override", tmp_path / "research.db")
    store.init_db()
    store.set_setting("daily_budget", "1.00")
    for name in ("First", "Second", "Third"):
        store.add_topic(name)


def test_concurrent_topics_reserve_budget_before_launch(isolated_store, monkeypatch):
    ready = Barrier(2, timeout=5)
    release = Event()
    launched = []
    create = usage.create_journal

    def setup(path):
        create(path)
        ready.wait()

    def run(topic, *args, **kwargs):
        launched.append(topic["name"])
        assert release.wait(10)
        return {"status": "completed"}

    monkeypatch.setattr(usage, "create_journal", setup)
    monkeypatch.setattr(watchlist, "_research_topic", run)
    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(watchlist._run_topic, store.get_topic(name)) for name in ("First", "Second")]
        try:
            done, _ = wait(tasks, timeout=5, return_when=FIRST_COMPLETED)
            assert len(done) == 1
            assert "Budget unknown" in done.pop().result()["reason"]
            assert store.get_daily_usage() == (0, 1)
        finally:
            release.set()
        assert sorted(t.result()["status"] for t in tasks) == ["completed", "skipped"]
    assert len(launched) == 1


def install_child(tmp_path, monkeypatch, *, cost=0.6, fail=False, free=False, after=""):
    script_dir = Path(watchlist.__file__).resolve().parent
    child = tmp_path / "last30days.py"
    child.write_text(
        "import io, json, sys\n"
        f"sys.path.insert(0, {str(script_dir)!r})\n"
        "from lib import http, providers\n"
        f"payload = {{'choices': [{{'message': {{'content': 'ok'}}}}], 'usage': {{'cost': {cost!r}}}}}\n"
        "class Response(io.BytesIO):\n"
        "    status = 200\n"
        "def respond(req, timeout):\n"
        "    return Response(json.dumps(payload).encode())\n"
        "http._open_request = respond\n"
        + (
            "http.get('https://www.reddit.com/r/example.json')\n"
            if free else
            "providers.OpenRouterClient('dummy-key').generate_text('example/model', 'prompt')\n"
        )
        + ("raise SystemExit(1)\n" if fail else "")
        + after
        + "\ntopic = sys.argv[sys.argv.index('--') + 1]\n"
        "print(json.dumps({'topic': topic, 'range_from': '2026-01-01', 'range_to': '2026-04-01', "
        "'generated_at': '2026-04-01T00:00:00Z', 'provider_runtime': {'reasoning_provider': 'local', "
        "'planner_model': 'local', 'rerank_model': 'local'}, 'query_plan': {'intent': 'test', "
        "'freshness_mode': 'recent', 'cluster_mode': 'standard', 'raw_topic': topic}}))\n"
    )
    monkeypatch.setattr(watchlist, "SCRIPT_DIR", tmp_path)


def test_paid_topics_continue_below_budget_and_stop_at_limit(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(tmp_path, monkeypatch)
    watchlist.cmd_run_all(None)
    output = json.loads(capsys.readouterr().out)
    assert output["budget_used"] == pytest.approx(1.2)
    assert [row["status"] for row in output["results"]] == ["completed", "completed", "skipped"]


def test_spend_survives_later_child_failure(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(tmp_path, monkeypatch, cost=1.25, fail=True)
    watchlist.cmd_run_all(None)
    output = json.loads(capsys.readouterr().out)
    assert output["budget_used"] == pytest.approx(1.25)
    assert [row["status"] for row in output["results"]] == ["failed", "skipped", "skipped"]


def test_free_topics_do_not_consume_budget(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(tmp_path, monkeypatch, free=True)
    watchlist.cmd_run_all(None)
    output = json.loads(capsys.readouterr().out)
    assert output["budget_used"] == 0
    assert [row["status"] for row in output["results"]] == ["completed"] * 3


def test_missing_paid_cost_is_explicit_and_blocks_next_topic(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(tmp_path, monkeypatch, cost=None)
    watchlist.cmd_run_all(None)
    output = json.loads(capsys.readouterr().out)
    assert [row["status"] for row in output["results"]] == ["completed", "skipped", "skipped"]
    assert output["budget_unknown_runs"] == 1
    assert "unknown" in output["results"][1]["reason"].lower()


def test_completed_spend_survives_child_timeout(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(tmp_path, monkeypatch, cost=1.25, after="import time; time.sleep(60)\n")
    run = subprocess.run

    def short_timeout(*args, **kwargs):
        kwargs["timeout"] = 1
        return run(*args, **kwargs)

    monkeypatch.setattr(watchlist.subprocess, "run", short_timeout)
    watchlist.cmd_run_all(None)
    output = json.loads(capsys.readouterr().out)
    assert output["budget_used"] == pytest.approx(1.25)
    assert output["results"][0]["error"] == "timeout"
    assert [row["status"] for row in output["results"]] == ["failed", "skipped", "skipped"]


def test_partial_unknown_spend_retains_known_subtotal(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(
        tmp_path, monkeypatch, cost=0.4,
        after="http.post('https://api.openai.com/v1/responses', {'model': 'example'})\n",
    )
    watchlist.cmd_run_all(None)
    output = json.loads(capsys.readouterr().out)
    assert output["budget_used"] == pytest.approx(0.4)
    assert output["budget_unknown_runs"] == 1
    assert [row["status"] for row in output["results"]] == ["completed", "skipped", "skipped"]


def test_run_one_respects_spend_from_previous_failure(isolated_store, tmp_path, monkeypatch, capsys):
    install_child(tmp_path, monkeypatch, cost=1.25, fail=True)
    watchlist._run_topic(store.get_topic("First"))
    args = type("Args", (), {"topic": "Second"})()
    watchlist.cmd_run_one(args)
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "skipped"
    assert store.get_daily_cost() == pytest.approx(1.25)


@pytest.mark.parametrize(
    ("cost", "unknown", "reason"),
    [(1.25, 0, "Budget exceeded"), (0.4, 1, "Budget unknown")],
)
def test_removing_topic_preserves_budget_gate(isolated_store, cost, unknown, reason, capsys):
    first = store.get_topic("First")
    run_id = store.record_run(first["id"], status="failed", token_cost=cost)
    store.update_run(run_id, cost_unknown=unknown)
    watchlist.cmd_remove(SimpleNamespace(topic="First"))
    assert json.loads(capsys.readouterr().out)["action"] == "removed"

    watchlist.cmd_list(None)
    listing = json.loads(capsys.readouterr().out)
    assert [topic["name"] for topic in listing["topics"]] == ["Second", "Third"]
    assert listing["budget_used"] == pytest.approx(cost)
    assert listing["budget_unknown_runs"] == unknown
    watchlist.cmd_run_one(SimpleNamespace(topic="Second"))
    skipped = json.loads(capsys.readouterr().out)
    assert skipped["status"] == "skipped"
    assert skipped["reason"].startswith(reason)


def test_late_usage_for_removed_run_does_not_overwrite_a_new_run(isolated_store):
    third = store.get_topic("Third")
    removed_run = store.record_run(third["id"], status="running")
    store.update_run(removed_run, status="completed")
    assert store.remove_topic("Third")
    assert store.get_daily_usage()[1] == 1

    replacement = store.add_topic("Replacement")
    assert replacement["id"] == third["id"]
    current_run = store.record_run(replacement["id"], token_cost=0.25)
    assert current_run != removed_run
    assert store.store_findings(
        removed_run, third["id"], [{"source_url": "https://example.invalid/discarded"}],
    ) == {"new": 0, "updated": 0}
    store.update_run(removed_run, token_cost=1.25, cost_unknown=0)
    assert store.get_daily_cost() == pytest.approx(1.50)
    assert store.get_daily_usage()[1] == 0
    assert store.get_latest_completed_runs(replacement["id"])[0]["token_cost"] == 0.25
    assert store.get_stats()["runs_7d"] == 1
    assert not store.search_findings("discarded")


@pytest.mark.parametrize("failure", ["directory", "journal"])
def test_prelaunch_setup_failure_does_not_block_later_research(
    isolated_store, tmp_path, monkeypatch, capsys, failure,
):
    install_child(tmp_path, monkeypatch)
    topic = store.get_topic("First")
    with monkeypatch.context() as setup_failure:
        if failure == "directory":
            unavailable = tmp_path / "not-a-directory"
            unavailable.write_text("file blocks temporary directory creation")
            setup_failure.setattr(watchlist.tempfile, "tempdir", str(unavailable))
        else:
            original_open = usage.os.open

            def deny_journal(path, *args, **kwargs):
                if Path(path).name == "usage.db":
                    raise PermissionError("journal creation denied")
                return original_open(path, *args, **kwargs)

            setup_failure.setattr(usage.os, "open", deny_journal)
        with pytest.raises(OSError):
            watchlist._run_topic(topic)

    assert store.get_daily_usage()[1] == 0
    assert store.get_daily_cost() == 0
    watchlist.cmd_run_one(SimpleNamespace(topic="First"))
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "completed"
    assert store.get_daily_cost() == pytest.approx(0.6)
