"""Tests for the one-time post-value GitHub star prompt and exclusive CLI commands."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

import last30days as cli
from lib import env, permission_preflight, quality_nudge, report_checklist, schema, subproc


def _make_args(**overrides):
    defaults = {
        "mock": False,
        "record_fixtures": None,
        "cached_report": False,
        "discover": None,
        "hiring_signals": False,
        "no_research_persistence": False,
        "output": None,
        "emit": "compact",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _interactive_env(extra: dict[str, str] | None = None) -> dict[str, str]:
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
    base["CLAUDECODE"] = "1"
    if extra:
        base.update(extra)
    return base


def _headless_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = _interactive_env()
    for k in (
        *env.AGENT_HOST_ENV_VARS,
        *quality_nudge.INTERACTIVE_STAR_PROMPT_HOST_ENV_VARS,
        "LAST30DAYS_HOST_AGENT",
        "LAST30DAYS_HOST",
    ):
        base.pop(k, None)
    if extra:
        base.update(extra)
    return base


def _install_fake_gh(tmp_path: Path, script_body: str) -> tuple[Path, Path]:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "gh-calls.log"
    if os.name == "nt":
        py_script = bin_dir / "fake_gh.py"
        py_script.write_text(script_body, encoding="utf-8")
        wrapper = bin_dir / "gh.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n',
            encoding="utf-8",
        )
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
    user_body_raw: str | None = None,
    raw_star_stdout: str | None = None,
    token_value: str = "fake-bound-token-octocat",
    token_rc: int = 0,
    put_status: int = 204,
    sleep_s: float = 0.0,
) -> str:
    return f"""
import json, os, sys, time
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "argv": sys.argv[1:],
        "prompt_disabled": os.environ.get("GH_PROMPT_DISABLED"),
        "gh_token": os.environ.get("GH_TOKEN"),
    }}) + "\\n")
if {sleep_s!r} > 0:
    time.sleep({sleep_s!r})
argv = sys.argv[1:]
def write_raw(data: str) -> None:
    sys.stdout.buffer.write(data.encode("utf-8"))
    sys.stdout.buffer.flush()
if argv[:2] == ["auth", "token"]:
    if {token_rc!r} == 0:
        write_raw({token_value!r} + "\\n")
    sys.exit({token_rc!r})
if "-X" in argv and "PUT" in argv:
    status = {put_status!r}
    write_raw(f"HTTP/2.0 {{status}} \\r\\n\\r\\n")
    sys.exit(0 if status == 204 else 1)
if any("/user/starred/" in a for a in argv):
    if {raw_star_stdout!r} is not None:
        write_raw({raw_star_stdout!r})
        sys.exit(0)
    status = {star_status!r}
    write_raw(f"HTTP/2.0 {{status}} \\r\\n\\r\\n")
    sys.exit(0 if status == 204 else 1)
if "/user" in argv:
    status = {user_status!r}
    if {user_body_raw!r} is not None:
        body = {user_body_raw!r}
    else:
        body = json.dumps({{"login": {login!r}}}) if status == 200 else '{{"message": "nope"}}'
    write_raw(f"HTTP/2.0 {{status}} OK\\r\\ncontent-type: application/json\\r\\n\\r\\n{{body}}")
    sys.exit(0 if status == 200 else 1)
sys.exit(1)
"""


def test_three_runs_across_two_days_triggers_once_with_gh_ready(tmp_path):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(
        tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"),
    )
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    # 4 runs on day 1 must NEVER trigger or call gh.
    for _ in range(4):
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
    assert state == {
        "version": 1,
        "runs": 5,
        "first_run_date": "2026-12-19",
        "dismissed": True,
    }

    calls = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    assert all(c["prompt_disabled"] == "1" for c in calls)

    # Subsequent run on day 3 stays silent, makes zero gh calls, and does not recreate lock.
    lock_path = cfg_dir / quality_nudge.STAR_PROMPT_LOCK_FILENAME
    lock_path.unlink(missing_ok=True)
    res2 = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=4, total_items=25,
        config_dir=cfg_dir, today=date(2026, 12, 21), environ=run_env,
    )
    assert res2 is None
    assert not lock_path.exists()
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 2


def test_two_runs_across_two_days_waits_for_third_run(tmp_path):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(
        tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"),
    )
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    assert quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
        config_dir=cfg_dir, today=date(2026, 12, 19), environ=run_env,
    ) is None
    assert quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    ) is None
    assert not log_path.exists()

    # 3rd run (still >= day 2) triggers immediately.
    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    )
    assert res == "[last30days] STAR_OFFER: gh_ready:octocat"


@pytest.mark.parametrize(
    "host_var",
    [
        "CURSOR_AGENT",
        "ANTIGRAVITY_AGENT",
        "T3CODE_THREAD_ID",
        "OPENCLAW_SESSION_ID",
        "GEMINI_CLI",
        "HERMES_SESSION_ID",
        "OPENCODE",
    ],
)
def test_additional_interactive_hosts_count_and_trigger(tmp_path, host_var):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 2, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"))
    run_env = _headless_env({
        host_var: "1",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
    })

    with mock.patch.object(sys.stdin, "isatty", return_value=False), \
         mock.patch.object(sys.stdout, "isatty", return_value=False):
        res = quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        )
    assert res == "[last30days] STAR_OFFER: gh_ready:octocat"


def test_stdout_tty_with_piped_stdin_plan_is_interactive(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 2, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    run_env = _headless_env({"PATH": ""})

    with mock.patch.object(sys.stdin, "isatty", return_value=False), \
         mock.patch.object(sys.stdout, "isatty", return_value=True):
        # Redirected stdin without --plan - stays suppressed.
        assert quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=3, total_items=12,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        ) is None
        # Explicit --plan - with a TTY stdout counts as an interactive terminal run.
        res = quality_nudge.evaluate_star_prompt(
            _make_args(plan="-"), {}, exit_code=0, active_sources_count=3, total_items=12,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        )
    assert res == "[last30days] STAR_OFFER: link_only"


@pytest.mark.parametrize(
    "extra_env",
    [
        {"OPENCLAW_HOME": "/Users/test/.openclaw"},
        {"GEMINI_CLI_SYSTEM_SETTINGS_PATH": "/etc/gemini/settings.json"},
        {"GEMINI_CLI_VERSION": "0.1.0"},
        {"T3CODE_CLI_PATH": "/usr/local/bin/t3"},
        {"CLAUDE_AGENT_SDK_VERSION": "1.0.0"},
        {"CURSOR_AGENT": "0"},
        {"GEMINI_CLI": "false"},
        {"OPENCODE": "off"},
        {"ANTIGRAVITY_AGENT": "no"},
    ],
)
def test_passive_config_vars_and_falsey_markers_do_not_qualify(tmp_path, extra_env):
    cfg_dir = tmp_path / "cfg"
    run_env = _headless_env({"PATH": "", **extra_env})

    with mock.patch.object(sys.stdin, "isatty", return_value=False), \
         mock.patch.object(sys.stdout, "isatty", return_value=False):
        res = quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=4, total_items=30,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        )
    assert res is None
    assert not (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).exists()


def test_headless_non_tty_without_agent_host_signal_is_suppressed(tmp_path):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404))
    run_env = _headless_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    with mock.patch.object(sys.stdin, "isatty", return_value=False), \
         mock.patch.object(sys.stdout, "isatty", return_value=False):
        res = quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=4, total_items=30,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        )
    assert res is None
    assert not (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).exists()
    assert not log_path.exists()


def test_already_starred_204_silently_dismisses_forever(tmp_path):
    cfg_dir = tmp_path / "cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=204))
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    for _ in range(2):
        assert quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=3, total_items=10,
            config_dir=cfg_dir, today=date(2026, 12, 19), environ=run_env,
        ) is None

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
        ({"cached_report": True}, {}),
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
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", **extra_env})

    res = quality_nudge.evaluate_star_prompt(
        _make_args(**kwargs), {}, exit_code=0, active_sources_count=5, total_items=50,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
    )
    assert res is None
    assert not (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).exists()
    assert not log_path.exists()


def test_low_value_or_failed_runs_do_not_increment_counter(tmp_path):
    cfg_dir = tmp_path / "cfg"
    run_env = _interactive_env()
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
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", **extra_env})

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
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})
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


def test_malformed_http_and_malformed_login_and_get_timeout_fall_back_to_link_only(tmp_path):
    # 1. Malformed HTTP status line on GET /user/starred
    log1 = tmp_path / "log1.log"
    bin1, _ = _install_fake_gh(tmp_path / "b1", _fake_gh_script(log1, raw_star_stdout="NOT-HTTP\n\n"))
    mode, login = quality_nudge._probe_github_star_status(
        _interactive_env({"PATH": f"{bin1}{os.pathsep}{os.environ.get('PATH', '')}"})
    )
    assert (mode, login) == ("link_only", None)

    # 2. Malformed JSON on GET /user
    log2 = tmp_path / "log2.log"
    bin2, _ = _install_fake_gh(
        tmp_path / "b2", _fake_gh_script(log2, star_status=404, user_body_raw="{broken"),
    )
    mode, login = quality_nudge._probe_github_star_status(
        _interactive_env({"PATH": f"{bin2}{os.pathsep}{os.environ.get('PATH', '')}"})
    )
    assert (mode, login) == ("link_only", None)

    # 3. GET timeout returns link_only without crashing
    with mock.patch.object(
        quality_nudge.subproc, "run_with_timeout", side_effect=subproc.SubprocTimeout("timed out"),
    ):
        mode, login = quality_nudge._probe_github_star_status(
            _interactive_env({"PATH": f"{bin1}{os.pathsep}{os.environ.get('PATH', '')}"})
        )
    assert (mode, login) == ("link_only", None)


@pytest.mark.parametrize(
    "bad_content",
    [
        "{not json",
        json.dumps({"version": 99, "runs": 0, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": True, "runs": 0, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1.0, "runs": 0, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": True, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": -1, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": 3, "first_run_date": None, "dismissed": False}),
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-99-99", "dismissed": False}),
        "x" * 5000,
    ],
)
def test_damaged_state_fails_closed_without_creating_lock_or_resetting(tmp_path, bad_content):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    state_path = cfg_dir / quality_nudge.STAR_PROMPT_FILENAME
    state_path.write_text(bad_content, encoding="utf-8")

    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=_interactive_env(),
    )
    assert res is None
    assert state_path.read_text(encoding="utf-8") == bad_content
    assert not (cfg_dir / quality_nudge.STAR_PROMPT_LOCK_FILENAME).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_symlink_state_file_rejected_fail_closed(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    target = tmp_path / "victim.txt"
    target.write_text("do not touch", encoding="utf-8")
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).symlink_to(target)

    res = quality_nudge.evaluate_star_prompt(
        _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
        config_dir=cfg_dir, today=date(2026, 12, 20), environ=_interactive_env(),
    )
    assert res is None
    ok, msg = quality_nudge.dismiss_star_prompt(config_dir=cfg_dir)
    assert ok is False
    assert "Cannot update" in msg
    assert target.read_text(encoding="utf-8") == "do not touch"


def test_junction_parent_directory_rejected_before_mkdir(tmp_path):
    fake_parent = tmp_path / "junction-cfg"
    with mock.patch.object(os.path, "isjunction", side_effect=lambda p: Path(p) == fake_parent, create=True):
        res = quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
            config_dir=fake_parent, today=date(2026, 12, 20), environ=_interactive_env(),
        )
    assert res is None
    assert not fake_parent.exists()


def test_bounded_lock_contention_skips_silently_without_stalling(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    with mock.patch.object(
        quality_nudge, "_star_prompt_lock", side_effect=quality_nudge._StarPromptLockBusy("busy"),
    ):
        res = quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=_interactive_env(),
        )
    assert res is None


def test_concurrent_runs_only_claim_offer_once(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"))
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    def _worker(_):
        return quality_nudge.evaluate_star_prompt(
            _make_args(), {}, exit_code=0, active_sources_count=4, total_items=20,
            config_dir=cfg_dir, today=date(2026, 12, 20), environ=run_env,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(6)))

    offers = [r for r in results if r is not None]
    assert offers == ["[last30days] STAR_OFFER: gh_ready:octocat"]
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 2


@pytest.mark.parametrize("opt_out_key", ["LAST30DAYS_NO_STAR_PROMPT", "DO_NOT_TRACK"])
def test_global_env_opt_outs_beat_project_env(tmp_path, monkeypatch, opt_out_key):
    cfg_dir = tmp_path / "global_cfg"
    cfg_dir.mkdir()
    (cfg_dir / ".env").write_text(
        f"{opt_out_key}=1\nLAST30DAYS_TRUST_PROJECT_CONFIG=1\n", encoding="utf-8",
    )
    proj_dir = tmp_path / "proj"
    (proj_dir / ".claude").mkdir(parents=True)
    (proj_dir / ".claude" / "last30days.env").write_text(f"{opt_out_key}=0\n", encoding="utf-8")

    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(env, "CONFIG_FILE", cfg_dir / ".env")
    monkeypatch.chdir(proj_dir)
    monkeypatch.delenv("LAST30DAYS_NO_STAR_PROMPT", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)

    cfg = env.get_config(policy=env.ConfigLoadPolicy(load_secret_stores=False))
    assert env.star_prompt_disabled(cfg, {}) is True


def test_star_repo_binds_token_to_verified_login_and_handles_errors_and_timeouts(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    state_path = cfg_dir / quality_nudge.STAR_PROMPT_FILENAME
    pending = {"version": 1, "runs": 4, "first_run_date": "2026-12-18", "dismissed": False}
    state_path.write_text(json.dumps(pending), encoding="utf-8")

    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(
        tmp_path,
        _fake_gh_script(log_path, login="octocat", token_value="bound-tok-123", put_status=204),
    )
    run_env = _interactive_env({"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"})

    # 1. Account mismatch refuses BEFORE PUT and does NOT dismiss pending state
    rc_mis, msg_mis = quality_nudge.star_repo_via_gh(
        expected_login="someone-else", config_dir=cfg_dir, environ=run_env,
    )
    assert rc_mis == 1
    assert "does not match" in msg_mis
    calls = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines()]
    assert not any("PUT" in c["argv"] for c in calls)
    assert json.loads(state_path.read_text(encoding="utf-8"))["dismissed"] is False

    # 2. Invalid expected login rejected before spawning gh
    log_path.unlink()
    rc_bad, _ = quality_nudge.star_repo_via_gh(
        expected_login="bad;login", config_dir=cfg_dir, environ=run_env,
    )
    assert rc_bad == 2
    assert not log_path.exists()

    # 3. Matching login binds GH_TOKEN via `gh auth token --user octocat` and executes PUT
    rc_ok, msg_ok = quality_nudge.star_repo_via_gh(
        expected_login="octocat", config_dir=cfg_dir, environ=run_env,
    )
    assert rc_ok == 0
    assert "Starred mvanhorn/last30days-skill on GitHub as @octocat" in msg_ok
    calls = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines()]
    assert any(c["argv"][:2] == ["auth", "token"] and "--user" in c["argv"] and "octocat" in c["argv"] for c in calls)
    put_calls = [c for c in calls if "PUT" in c["argv"]]
    assert len(put_calls) == 1
    assert put_calls[0]["gh_token"] == "bound-tok-123"
    assert json.loads(state_path.read_text(encoding="utf-8"))["dismissed"] is True

    # 4. Failed dismissal write after successful PUT emits warning instead of silently dropping it
    with mock.patch.object(quality_nudge, "dismiss_star_prompt", return_value=(False, "disk read-only")):
        rc_warn, msg_warn = quality_nudge.star_repo_via_gh(
            expected_login="octocat", config_dir=cfg_dir, environ=run_env,
        )
    assert rc_warn == 0
    assert "warning: could not save local dismissal" in msg_warn

    # 5. Non-204 PUT returns exit 1 with manual link
    log_fail = tmp_path / "gh-fail.log"
    bin_fail, _ = _install_fake_gh(
        tmp_path / "bfail", _fake_gh_script(log_fail, login="octocat", put_status=403),
    )
    rc_403, msg_403 = quality_nudge.star_repo_via_gh(
        expected_login="octocat",
        config_dir=cfg_dir,
        environ=_interactive_env({"PATH": f"{bin_fail}{os.pathsep}{os.environ.get('PATH', '')}"}),
    )
    assert rc_403 == 1
    assert quality_nudge.STAR_PROMPT_URL in msg_403

    # 6. PUT timeout returns exit 1 and NEVER retries the PUT
    call_count = {"put": 0}
    real_run = subproc.run_with_timeout

    def _timeout_on_put(cmd, **kw):
        if "PUT" in cmd:
            call_count["put"] += 1
            raise subproc.SubprocTimeout("put timed out")
        return real_run(cmd, **kw)

    with mock.patch.object(quality_nudge.subproc, "run_with_timeout", side_effect=_timeout_on_put):
        rc_to, msg_to = quality_nudge.star_repo_via_gh(
            expected_login="octocat", config_dir=cfg_dir, environ=run_env,
        )
    assert rc_to == 1
    assert call_count["put"] == 1
    assert "not retried" in msg_to


def test_resolve_gh_user_token_uses_in_memory_pipe_capture_never_tempfile():
    captured_kwargs = []

    def _fake_run(cmd, **kw):
        captured_kwargs.append((cmd, kw))
        return subproc.SubprocResult(returncode=0, stdout="gho_secret_token_value\n", stderr="")

    with mock.patch.object(quality_nudge.subproc, "run_with_timeout", side_effect=_fake_run):
        tok = quality_nudge._resolve_gh_user_token("/usr/bin/gh", {"GH_PROMPT_DISABLED": "1"}, "octocat")

    assert tok == "gho_secret_token_value"
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0][1].get("capture_limit_bytes") is None

    # Oversized token output is rejected
    with mock.patch.object(
        quality_nudge.subproc,
        "run_with_timeout",
        return_value=subproc.SubprocResult(returncode=0, stdout="x" * 5000, stderr=""),
    ):
        assert quality_nudge._resolve_gh_user_token("/usr/bin/gh", {}, "octocat") is None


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


def test_cli_preflight_star_prompt_disclosure_matches_runtime_eligibility(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "fresh-cfg"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404))
    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    for key in (
        "CI", "GITHUB_ACTIONS", "LAST30DAYS_NO_STAR_PROMPT", "DO_NOT_TRACK",
        "LAST30DAYS_NO_REPORT_CHECKLIST", "LAST30DAYS_SCHEDULED_RUN",
        "LAST30DAYS_HOST", "GH_TOKEN", "GITHUB_TOKEN", "GH_HOST",
    ):
        monkeypatch.delenv(key, raising=False)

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

    def _run_preflight(extra_argv: list[str]) -> tuple[dict, str]:
        diag_copy = dict(diag)
        diag_copy["permission_preflight"] = permission_preflight.build({}, diag_copy)
        out_json = io.StringIO()
        out_text = io.StringIO()
        with mock.patch.object(cli.env, "get_config", return_value={}), \
             mock.patch.object(cli.pipeline, "diagnose", return_value=diag_copy):
            with mock.patch.object(sys, "argv", ["last30days.py", "--preflight", "--emit=json", *extra_argv]):
                with redirect_stdout(out_json), redirect_stderr(io.StringIO()):
                    assert cli.main() == 0
            diag_copy2 = dict(diag)
            diag_copy2["permission_preflight"] = permission_preflight.build({}, diag_copy2)
            with mock.patch.object(cli.pipeline, "diagnose", return_value=diag_copy2), \
                 mock.patch.object(sys, "argv", ["last30days.py", "--preflight", *extra_argv]):
                with redirect_stdout(out_text), redirect_stderr(io.StringIO()):
                    assert cli.main() == 0
        return json.loads(out_json.getvalue()), out_text.getvalue()

    # 1. Eligible interactive run discloses star_prompt_state and Star check without writing files or calling gh.
    payload, text = _run_preflight([])
    assert any(w["kind"] == "star_prompt_state" for w in payload["conditional_writes"])
    assert "Star check: one-time read-only github.com/user/starred" in text
    assert not cfg_dir.exists()
    assert not log_path.exists()

    # 2. --output and --hiring-signals suppress star_prompt_state in both JSON and text;
    #    --emit=html suppresses it in text preflight.
    for extra in (["--output", str(tmp_path / "r.md")], ["--hiring-signals"]):
        payload, text = _run_preflight(extra)
        assert not any(w["kind"] == "star_prompt_state" for w in payload["conditional_writes"]), extra
        assert "Star check:" not in text, extra

    diag_html = dict(diag)
    diag_html["permission_preflight"] = permission_preflight.build({}, diag_html)
    out_html = io.StringIO()
    with mock.patch.object(cli.env, "get_config", return_value={}), \
         mock.patch.object(cli.pipeline, "diagnose", return_value=diag_html), \
         mock.patch.object(sys, "argv", ["last30days.py", "--preflight", "--emit=html"]):
        with redirect_stdout(out_html), redirect_stderr(io.StringIO()):
            assert cli.main() == 0
    assert "Star prompt state" not in out_html.getvalue()
    assert "Star check:" not in out_html.getvalue()

    # 3. GH_TOKEN hides Star check while keeping local counter disclosure absent on CI.
    monkeypatch.setenv("GH_TOKEN", "ghp_ci")
    _, text_gh_tok = _run_preflight([])
    assert "Star check:" not in text_gh_tok
    monkeypatch.delenv("GH_TOKEN")

    monkeypatch.setenv("CI", "1")
    payload_ci, text_ci = _run_preflight([])
    assert not any(w["kind"] == "star_prompt_state" for w in payload_ci["conditional_writes"])
    assert "Star check:" not in text_ci
    monkeypatch.delenv("CI")

    # 4. Dismissed state hides both.
    cfg_dir.mkdir()
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 5, "first_run_date": "2026-12-18", "dismissed": True}),
        encoding="utf-8",
    )
    payload_dis, text_dis = _run_preflight([])
    assert not any(w["kind"] == "star_prompt_state" for w in payload_dis["conditional_writes"])
    assert "Star check:" not in text_dis


def test_post_render_hook_emits_stderr_marker_only_and_counts_comparison_reports(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 4, "first_run_date": "2026-12-18", "dismissed": False}),
        encoding="utf-8",
    )
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"))
    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    for key in (
        "CI", "GITHUB_ACTIONS", "LAST30DAYS_NO_STAR_PROMPT", "DO_NOT_TRACK",
        "LAST30DAYS_NO_REPORT_CHECKLIST", "LAST30DAYS_SCHEDULED_RUN",
        "LAST30DAYS_HOST", "GH_TOKEN", "GITHUB_TOKEN", "GH_HOST",
    ):
        monkeypatch.delenv(key, raising=False)

    # Build two entity reports that together exceed 3 sources and 10 items.
    def _dummy_report(topic: str, items_by_source: dict):
        return SimpleNamespace(items_by_source=items_by_source, topic=topic)

    ent_a = _dummy_report("Alpha", {"reddit": [1, 2, 3], "hackernews": [4, 5]})
    ent_b = _dummy_report("Beta", {"github": [6, 7, 8], "polymarket": [9, 10, 11]})
    src_cnt, item_cnt = cli._star_prompt_report_metrics(ent_a, [("Alpha", ent_a), ("Beta", ent_b)])
    assert src_cnt == 4
    assert item_cnt == 11

    # Exercise the actual last30days.py post-render evaluator (staying silent on
    # exit_code=1 and returning the marker on exit_code=0).
    assert cli._evaluate_star_prompt_after_render(
        _make_args(), {}, report=ent_a, entity_reports=[("Alpha", ent_a), ("Beta", ent_b)],
        exit_code=1, today=date(2026, 12, 20),
    ) is None
    assert json.loads((cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).read_text(encoding="utf-8"))["dismissed"] is False

    offer = cli._evaluate_star_prompt_after_render(
        _make_args(), {}, report=ent_a, entity_reports=[("Alpha", ent_a), ("Beta", ent_b)],
        exit_code=0, today=date(2026, 12, 20),
    )
    assert offer == "[last30days] STAR_OFFER: gh_ready:octocat"


def test_report_checklist_surfaces_validated_star_offer_only():
    gh_block = report_checklist.build(
        "🌐 last30days · Test",
        environ={"CLAUDECODE": "1"},
        star_offer="[last30days] STAR_OFFER: gh_ready:octocat",
    )
    assert "STAR_OFFER: gh_ready:octocat" in gh_block
    assert "references/followups.md" in gh_block
    assert "deferred onboarding" in gh_block
    assert "non-modal" in gh_block
    assert '--star-repo --expected-login "octocat"' in gh_block
    assert "https://github.com/mvanhorn/last30days-skill" in gh_block

    link_block = report_checklist.build(
        "🌐 last30days · Test",
        environ={"CLAUDECODE": "1"},
        star_offer="[last30days] STAR_OFFER: link_only",
    )
    assert "STAR_OFFER: link_only" in link_block
    assert "references/followups.md" in link_block
    assert "deferred onboarding" in link_block
    assert "https://github.com/mvanhorn/last30days-skill" in link_block

    # Untrusted / malformed strings must never enter the checklist.
    bad_block = report_checklist.build(
        "🌐 last30days · Test",
        environ={"CLAUDECODE": "1"},
        star_offer="[last30days] STAR_OFFER: gh_ready:bad;rm -rf /",
    )
    assert "STAR_OFFER" not in bad_block


def test_render_save_and_print_surfaces_star_offer_in_stdout_checklist_and_stderr_but_not_saved_file(
    tmp_path, monkeypatch,
):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    prior_date = (date.today() - timedelta(days=2)).isoformat()
    (cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).write_text(
        json.dumps({"version": 1, "runs": 2, "first_run_date": prior_date, "dismissed": False}),
        encoding="utf-8",
    )
    save_dir = tmp_path / "saved"
    log_path = tmp_path / "gh-calls.log"
    bin_dir, _ = _install_fake_gh(tmp_path, _fake_gh_script(log_path, star_status=404, login="octocat"))
    monkeypatch.setattr(env, "CONFIG_DIR", cfg_dir)
    monkeypatch.setenv("CURSOR_AGENT", "1")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    for key in (
        "CI", "GITHUB_ACTIONS", "LAST30DAYS_NO_STAR_PROMPT", "DO_NOT_TRACK",
        "LAST30DAYS_NO_REPORT_CHECKLIST", "LAST30DAYS_SCHEDULED_RUN",
        "LAST30DAYS_HOST", "GH_TOKEN", "GITHUB_TOKEN", "GH_HOST",
    ):
        monkeypatch.delenv(key, raising=False)

    report = schema.Report(
        topic="Test Topic",
        range_from="2026-11-20",
        range_to="2026-12-20",
        generated_at="2026-12-20T00:00:00Z",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="local",
            planner_model="host",
            rerank_model="local",
        ),
        query_plan=schema.QueryPlan(
            intent="general",
            freshness_mode="balanced_recent",
            cluster_mode="none",
            raw_topic="Test Topic",
            subqueries=[],
            source_weights={},
        ),
        clusters=[],
        ranked_candidates=[],
        items_by_source={
            "reddit": [1, 2, 3, 4],
            "hackernews": [5, 6, 7],
            "github": [8, 9, 10],
        },
        errors_by_source={},
    )
    args = SimpleNamespace(
        topic=["Test Topic"],
        emit="compact",
        save_dir=str(save_dir),
        save_suffix="",
        output=None,
        publish_html=False,
        publish=False,
        mock=False,
        record_fixtures=None,
        cached_report=False,
        discover=None,
        hiring_signals=False,
        no_research_persistence=False,
        register=None,
        json_profile="default",
        fun_level=None,
        strict=False,
        competitors=None,
        competitors_list=None,
        competitors_plan=None,
        drill=False,
    )

    # Cached/drill/freshness path (allow_star_prompt=False) must NOT call the evaluator
    # or mutate runs/dismissed state.
    with mock.patch.object(cli, "emit_output", return_value="🌐 last30days · Test Topic\n"), \
         mock.patch.object(cli.render, "render_full", return_value="🌐 last30days · Full Saved Report\n"), \
         mock.patch.object(quality_nudge, "evaluate_star_prompt", wraps=quality_nudge.evaluate_star_prompt) as eval_spy, \
         redirect_stdout(io.StringIO()) as out_cached, redirect_stderr(io.StringIO()) as err_cached:
        rc = cli._render_save_and_print(args, report, None, None, {}, allow_star_prompt=False)
    assert rc == 0
    assert eval_spy.call_count == 0
    assert "STAR_OFFER" not in out_cached.getvalue()
    assert "STAR_OFFER" not in err_cached.getvalue()
    cached_state = json.loads((cfg_dir / quality_nudge.STAR_PROMPT_FILENAME).read_text(encoding="utf-8"))
    assert cached_state["runs"] == 2
    assert cached_state["dismissed"] is False

    # Fresh research path (allow_star_prompt=True) puts validated STAR_OFFER in both
    # compact stdout checklist (so stdout-only hosts match SKILL.md routing) and stderr,
    # never in the saved artifact.
    with mock.patch.object(cli, "emit_output", return_value="🌐 last30days · Test Topic\n"), \
         mock.patch.object(cli.render, "render_full", return_value="🌐 last30days · Full Saved Report\n"), \
         redirect_stdout(io.StringIO()) as out_live, redirect_stderr(io.StringIO()) as err_live:
        rc2 = cli._render_save_and_print(args, report, None, None, {}, allow_star_prompt=True)
    assert rc2 == 0
    assert "STAR_OFFER: gh_ready:octocat" in out_live.getvalue()
    assert "references/followups.md" in out_live.getvalue()
    assert '--star-repo --expected-login "octocat"' in out_live.getvalue()
    assert "[last30days] STAR_OFFER: gh_ready:octocat" in err_live.getvalue()
    saved_files = list(save_dir.rglob("*.md"))
    assert saved_files, "expected _render_save_and_print to write a saved markdown artifact"
    for saved_file in saved_files:
        saved_text = saved_file.read_text(encoding="utf-8")
        assert "STAR_OFFER" not in saved_text
