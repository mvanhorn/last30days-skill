"""Tests for the one-time post-value GitHub star prompt and exclusive CLI commands."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import io
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

import last30days as cli
from lib import env, permission_preflight, quality_nudge


def _make_args(**overrides):
    defaults = {
        "mock": False,
        "record_fixtures": None,
        "discover": None,
        "hiring_signals": False,
        "no_research_persistence": False,
        "output": None,
        "emit": "compact",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in {
            "CI",
            "GITHUB_ACTIONS",
            "DO_NOT_TRACK",
            "LAST30DAYS_NO_STAR_PROMPT",
            "LAST30DAYS_NO_REPORT_CHECKLIST",
            "LAST30DAYS_SCHEDULED_RUN",
            "LAST30DAYS_HOST",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GH_HOST",
        }
    }
    if extra:
        base.update(extra)
    return base


def _install_fake_gh(tmp_path: Path, script_body: str) -> tuple[Path, Path]:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    log_path = tmp_path / "gh-calls.log"
    if os.name == "nt":
        py_script = bin_dir / "fake_gh.py"
        py_script.write_text(script_body, encoding="utf-8")
        wrapper = bin_dir / "gh.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = bin_dir / "gh"
        wrapper.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
        wrapper.chmod(0o755)
    return bin_dir, log_path


def _fake_gh_script(
    log_path: Path,
    *,
    star_status: int = 404,
    user_status: int = 200,
    login: str = "octocat",
    put_status: int = 204,
    sleep_s: float = 0.0,
) -> str:
    return f"""
import json, os, sys, time
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "prompt_disabled": os.environ.get("GH_PROMPT_DISABLED")}}) + "\\n")
if {sleep_s!r} > 0:
    time.sleep({sleep_s!r})
argv = sys.argv[1:]
if "-X" in argv and "PUT" in argv:
    status = {put_status!r}
    sys.stdout.write(f"HTTP/2.0 {{status}} \\r\\n\\r\\n")
    sys.exit(0 if status == 204 else 1)
if any("/user/starred/" in a for a in argv):
    status = {star_status!r}
    sys.stdout.write(f"HTTP/2.0 {{status}} \\r\\n\\r\\n")
    sys.exit(0 if status == 204 else 1)
if "/user" in argv:
    status = {user_status!r}
    body = json.dumps({{"login": {login!r}}}) if status == 200 else "{{\\"message\\": \\"nope\\"}}"
    sys.stdout.write(f"HTTP/2.0 {{status}} OK\\r\\ncontent-type: application/json\\r\\n\\r\\n{{body}}")
    sys.exit(0 if status == 200 else 1)
sys.exit(1)
"""


def test_five_runs_across_two_days_triggers_once_with_gh_ready(tmp_path):
    cfg_dir = tmp_path / "cfg"
    bin_dir, log_path = _install_fake_gh(
        tmp_path,
        _fake_gh_script(log_path := tmp_path / "gh-calls.log", star_status=404, login="octocat"),
    )
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    # 6 runs on day 1 must NEVER trigger or call gh.
    for _ in range(6):
        res = quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
            config_dir=cfg_dir, today=date(2026, 12, 19), environ=run_env,
        )
        assert res is None
    assert not log_path.exists()

    # Day 2 triggers once with gh_ready:<login> and persists dismissed=True.
    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    )
    assert res == "[last30days] STAR_OFFER: gh_ready:octocat"
    state = json.loads((cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).read_text(encoding="utf-8"))
    assert state["dismissed"] is True
    assert state["runs"] == 7
    assert state["first_run_date"] == "2026-12-19"

    calls = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    assert all(c["prompt_disabled"] == "1" for c in calls)

    # Subsequent run on day 3 stays completely silent with zero new gh calls.
    res2 = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=4, total_items=25,
        config_dir=cfg_dir, today=date(2026, 12, 21), environ=run_env,
    )
    assert res2 is None
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 2


def test_already_starred_204_silently_dismisses_forever(tmp_path):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=204))
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    # Seed 4 runs on day 1
    for _ in range(4):
        assert quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=3, total_items=10,
            config_dir=cfg_dir, today=date(2026, 12, 19), environ=run_env,
        ) is None

    # 5th run on day 2 sees 204 -> returns None and stays dismissed forever.
    assert quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=10,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    ) is None
    state = json.loads((cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).read_text(encoding="utf-8"))
    assert state["dismissed"] is True
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.parametrize(
    "kwargs,extra_env",
    [
        ({"mock": True}, {}),
        ({"record_fixtures": "/tmp/fix"}, {}),
        ({"discover": "tech"}, {}),
        ({"hiring_signals": True}, {}),
        ({"no_research_persistence": True}, {}),
        ({"output": "/tmp/out.md"}, {}),
        ({"emit": "json"}, {}),
        ({"emit": "md"}, {}),
        ({"emit": "html"}, {}),
        ({}, {"LAST30DAYS_NO_STAR_PROMPT": "1"}),
        ({}, {"DO_NOT_TRACK": "1"}),
        ({}, {"LAST30DAYS_NO_REPORT_CHECKLIST": "1"}),
        ({}, {"LAST30DAYS_SCHEDULED_RUN": "1"}),
        ({}, {"LAST30DAYS_HOST": "grok-bot"}),
        ({}, {"CI": "true"}),
        ({}, {"GITHUB_ACTIONS": "true"}),
    ],
)
def test_suppression_paths_never_write_state_or_call_gh(tmp_path, kwargs, extra_env):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404))
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", **extra_env})

    res = quality_nudge.evaluate_star_prompt(
        _make_args(**kwargs), {}, exit_code=0, active_sources_count=5, total_items=50,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    )
    assert res is None
    assert not (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).exists()
    assert not log_path.exists()


def test_low_value_or_failed_runs_do_not_increment_counter(tmp_path):
    cfg_dir = tmp_path / "cfg"
    run_env = _clean_env()
    for exit_code, sources, items in [(1, 4, 20), (0, 2, 20), (0, 4, 9)]:
        assert quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=exit_code, active_sources_count=sources, total_items=items,
            config_dir=cfg_dir, today=date(2026, 12, 19), environ=run_env,
        ) is None
    assert not (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).exists()


@pytest.mark.parametrize(
    "extra_env",
    [
        {"GH_TOKEN": "ghp_automation_token"},
        {"GITHUB_TOKEN": "ghp_ci_token"},
        {"GH_HOST": "github.enterprise.internal"},
    ],
)
def test_automation_token_or_enterprise_host_skips_gh_and_falls_back_to_link_only(tmp_path, extra_env):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404))
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", **extra_env})

    cfg_dir.mkdir(parents=True)
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=15,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    )
    assert res == "[last30days] STAR_OFFER: link_only"
    assert not log_path.exists()


@pytest.mark.parametrize("star_status", [200, 304, 401, 403, 500])
def test_unexpected_gh_status_falls_back_to_link_only(tmp_path, star_status):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=star_status))
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})
    cfg_dir.mkdir(parents=True)
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=15,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    )
    assert res == "[last30days] STAR_OFFER: link_only"


@pytest.mark.parametrize(
    "bad_content",
    [
        "{not json",
        json.dumps({"version": 99, "runs": 0, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": True, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": -1, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-99-99", "dismissed": False}),
        "x" * 5000,
    ],
)
def test_damaged_state_fails_closed_without_resetting(tmp_path, bad_content):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    state_path = cfg_dir / quality_nudge.STAR_PROMPT_FILENAME
    state_path.write_text(bad_content, encoding="utf-8")

    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=_clean_env(),
    )
    assert res is None
    assert state_path.read_text(encoding="utf-8") == bad_content


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_symlink_state_file_rejected_fail_closed(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    target = tmp_path / "victim.txt"
    target.write_text("do not touch", encoding="utf-8")
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).symlink_to(target)

    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=_clean_env(),
    )
    assert res is None
    ok, msg = quality_nudge.dismiss_star_prompt(config_dir=cfg_dir)
    assert ok is False
    assert "Cannot update" in msg
    assert target.read_text(encoding="utf-8") == "do not touch"


def test_concurrent_runs_only_claim_offer_once(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"))
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    def _worker(_):
        return quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(6)))

    offers = [r for r in results if r is not None]
    assert offers == ["[last30days] STAR_OFFER: gh_ready:octocat"]
    # Only the single winning worker probed gh.
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 2


def test_global_env_opt_out_beats_project_env(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "global_cfg"
    cfg_dir.mkdir()
    (cfg_dir / ".env").write_text("LAST30DAYS_NO_STAR_PROMPT=1\nLAST30DAYS_TRUST_PROJECT_CONFIG=1\n", encoding="utf-8")
    proj_dir = tmp_path / "proj"
    (proj_dir / ".claude").mkdir(parents=True)
    (proj_dir / ".claude" / "last30days.env").write_text("LAST30DAYS_NO_STAR_PROMPT=0\n", encoding="utf-8")

    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(env, "CONFIG_FILE", cfg_dir / ".env")
    monkeypatch.chdir(proj_dir)
    monkeypatch.delenv("LAST30DAYS_NO_STAR_PROMPT", raising=False)

    cfg = env.get_config(policy=env.ConfigLoadPolicy(load_secret_stores=False))
    assert env.star_prompt_disabled(cfg, {}) is True


def test_star_repo_via_gh_verifies_login_and_handles_mismatch_and_timeout(tmp_path):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, login="octocat", put_status=204))
    run_env = _clean_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    # Matching login succeeds with PUT
    rc, msg = quality_nudge.star_repo_via_gh(
        expected_login="octocat", config_dir=cfg_dir, environ=run_env,
    )
    assert rc == 0
    assert "Starred mvanhorn/last30days-skill on GitHub as @octocat" in msg

    # Account mismatch refuses BEFORE calling PUT
    log_path.unlink()
    rc2, msg2 = quality_nudge.star_repo_via_gh(
        expected_login="someone-else", config_dir=cfg_dir, environ=run_env,
    )
    assert rc2 == 1
    assert "does not match" in msg2
    calls = [json.loads(ln)["argv"] for ln in log_path.read_text(encoding="utf-8").splitlines()]
    assert not any("PUT" in argv for argv in calls)

    # Invalid expected login rejected before spawning gh
    log_path.unlink()
    rc3, _ = quality_nudge.star_repo_via_gh(
        expected_login="bad;login", config_dir=cfg_dir, environ=run_env,
    )
    assert rc3 == 2
    assert not log_path.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["--dismiss-star-prompt", "--preflight"],
        ["--dismiss-star-prompt", "--diagnose"],
        ["--dismiss-star-prompt", "OpenAI"],
        ["--dismiss-star-prompt", "--dismiss-star-prompt"],
        ["--dismiss-star-prompt", "--star-repo"],
        ["--star-repo", "--preflight"],
        ["--star-repo", "--diagnose"],
        ["--star-repo", "OpenAI"],
        ["--expected-login", "octocat"],
    ],
)
def test_exclusive_star_cli_commands_reject_mixed_arguments(tmp_path, monkeypatch, argv):
    monkeypatch.setattr(env, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(sys, "argv", ["last30days.py", *argv])
    with mock.patch.object(cli.env, "get_config", side_effect=AssertionError("must not load config")):
        stderr = io.StringIO()
        stdout = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr), mock.patch.object(sys, "stdout", stdout):
            rc = cli.main()
    assert rc == 2
    assert not (tmp_path / "cfg" / quality_nudge.STAR_PROMPT_FILENAME).exists()


def test_dismiss_star_prompt_cli_persists_state_preserving_counter(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    state_path = cfg_dir / quality_nudge.STAR_PROMPT_FILENAME
    state_path.write_text(
        json.dumps({"version": 1, "runs": 3, "first_run_date": "2026-12-15", "dismissed": False}),
        encoding="utf-8",
    )
    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(sys, "argv", ["last30days.py", "--dismiss-star-prompt"])
    with mock.patch.object(cli.env, "get_config", side_effect=AssertionError("must not load config")):
        stdout = io.StringIO()
        with mock.patch.object(sys, "stdout", stdout):
            rc = cli.main()
    assert rc == 0
    assert "Star prompt dismissed" in stdout.getvalue()
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved == {"version": 1, "runs": 3, "first_run_date": "2026-12-15", "dismissed": True}


def test_preflight_discloses_star_prompt_without_creating_files_or_calling_gh(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "fresh-cfg"
    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.delenv("LAST30DAYS_NO_STAR_PROMPT", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    monkeypatch.delenv("LAST30DAYS_NO_REPORT_CHECKLIST", raising=False)
    monkeypatch.delenv("LAST30DAYS_SCHEDULED_RUN", raising=False)

    diag = {
        "providers": {},
        "has_scrapecreators": False,
        "has_github": True,
        "available_sources": ["reddit", "hackernews", "polymarket", "github"],
        "safe": True,
        "config_source": "env_only",
        "ignored_project_config": None,
        "ignored_project_config_keys": [],
        "ignored_endpoint_overrides": [],
        "browser_cookies": {"mode": "plan_only", "browsers": [], "reads_values": False},
        "external_commands": {"yt-dlp": False, "digg-pp-cli": False, "gh": True},
        "credential_destinations": {"global_env": None},
        "local_writes": [],
        "native_search": False,
    }
    pf = permission_preflight.build({}, diag)
    pf["conditional_writes"].append(
        {"kind": "star_prompt_state", "path": str(cfg_dir / quality_nudge.STAR_PROMPT_FILENAME)}
    )
    text = permission_preflight.render_text(pf)
    assert "Star prompt state" in text
    assert "Star check: one-time read-only github.com/user/starred" in text
    assert not cfg_dir.exists()

    # Disabled via opt-out turns it off
    assert quality_nudge.would_write_star_prompt_state({"LAST30DAYS_NO_STAR_PROMPT": "1"}, config_dir=cfg_dir) is False
