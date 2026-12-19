"""The person-bio canary script, offline: label checks, scoring, no network."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "person_bio_canary.py"
_spec = importlib.util.spec_from_file_location("person_bio_canary", SCRIPT)
canary = importlib.util.module_from_spec(_spec)
# dataclasses looks the module up in sys.modules while the class is built.
sys.modules[_spec.name] = canary
_spec.loader.exec_module(canary)

CONFIRMED_ENGINE = """# last30days

## Person Profile

- Identity basis: results kept only when they name Corvel Analytics, corvel\\.example; profile current employer matches Corvel Analytics.
- Current role: Head of Forecasting at Corvel Analytics, since Apr 2022 (LinkedIn)
- Earlier roles (LinkedIn), newest first:
  - Senior Analyst at Brindle Insurance Group (Aug 2017 - Mar 2022)
- LinkedIn: checked, posts read.
- LinkedIn posts in the window: 0. First-party items in the window (LinkedIn, the person's own blog feed, resolved X and GitHub): 0.
- Older background, undated (open web, date unknown; background, not news):
  - Forecasting talk | "Ilse Tamberg of Corvel Analytics on demand planning\\." | [https://talks.example.org/f](https://talks.example.org/f)

## Ranked evidence
"""

HEDGED_ENGINE = """## Person Profile

- Identity: not verified, matched on name only; no employer or company was given to check the profile against. Basis: only LinkedIn profile with this exact name.
- Current role: Head of Partnerships at Saltmarsh Ferries, since Feb 2023 (LinkedIn)
- LinkedIn: checked, profile only; its posts were not read because the identity is not confirmed.
"""

CONFIRMED_REPORT = """# Ilse Tamberg

**Ilse Tamberg is Head of Forecasting at Corvel Analytics (since April 2022).** Before that she was a senior
analyst at Brindle Insurance Group from 2017 to 2022.

Quiet month: no LinkedIn posts in the window.
"""


def _label(**overrides):
    label = {
        "findable": True, "hedged": False, "identityTerms": ["Corvel Analytics"],
        "role": "Head of Forecasting", "backgroundFacts": ["demand planning"],
        "wrongRoles": ["Pastry Chef"],
    }
    label.update(overrides)
    return label


def _case(case_id="case-a", label=None, **attendee):
    return {
        "id": case_id,
        "attendee": {"name": "Ilse Tamberg", "email": "", **attendee},
        "label": _label() if label is None else label,
    }


def _write_cases(tmp_path, cases):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    return path


def _dirs(tmp_path, engine=None, report=None, case_id="case-a"):
    engine_dir, report_dir = tmp_path / "engine", tmp_path / "reports"
    engine_dir.mkdir()
    report_dir.mkdir()
    if engine is not None:
        (engine_dir / f"{case_id}.md").write_text(engine, encoding="utf-8")
    if report is not None:
        (report_dir / f"{case_id}.md").write_text(report, encoding="utf-8")
    return engine_dir, report_dir


@pytest.fixture
def no_subprocess(monkeypatch):
    calls = mock.Mock(side_effect=AssertionError("subprocess started without --live"))
    monkeypatch.setattr(canary.subprocess, "run", calls)
    return calls


@pytest.mark.parametrize("missing", ["findable", "hedged", "identityTerms", "role"])
def test_case_missing_a_label_field_fails_with_a_clear_message(tmp_path, capsys, no_subprocess, missing):
    label = _label()
    del label[missing]
    cases = _write_cases(tmp_path, [_case(label=label), _case("case-b")])
    engine_dir, report_dir = _dirs(tmp_path, CONFIRMED_ENGINE, CONFIRMED_REPORT)
    (engine_dir / "case-b.md").write_text(CONFIRMED_ENGINE, encoding="utf-8")
    (report_dir / "case-b.md").write_text(CONFIRMED_REPORT, encoding="utf-8")

    rc = canary.main(["--cases", str(cases), "--engine-dir", str(engine_dir), "--report-dir", str(report_dir)])

    out = capsys.readouterr().out
    assert rc == 1
    assert f"case 1: label is missing '{missing}'" in out
    assert "1 of 2 cases pass" in out
    no_subprocess.assert_not_called()


def test_case_without_a_label_object_fails_cleanly():
    result = canary.grade_case(1, {"id": "x", "attendee": {"name": "A B"}}, engine_dir=None, report_dir=None)
    assert result.problems == ["case has no 'label' object"]
    assert not result.passed


def test_without_live_no_engine_runs_and_ids_stay_hidden(tmp_path, capsys, no_subprocess):
    cases = _write_cases(tmp_path, [_case()])
    engine_dir, report_dir = _dirs(tmp_path, CONFIRMED_ENGINE, CONFIRMED_REPORT)

    rc = canary.main(["--cases", str(cases), "--engine-dir", str(engine_dir), "--report-dir", str(report_dir)])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "case-a" not in out
    assert "Ilse" not in out
    assert "1 of 1 cases pass" in out
    no_subprocess.assert_not_called()


def test_engine_checks_pass_for_the_right_person():
    checks, problems = canary.engine_checks(CONFIRMED_ENGINE, _label())
    assert problems == []
    assert checks == {
        "right_person": True, "role_present": True, "background_facts": True, "no_forbidden_facts": True,
    }


def test_engine_checks_catch_a_wrong_person_and_forbidden_facts():
    engine = CONFIRMED_ENGINE.replace("Head of Forecasting", "Pastry Chef")
    checks, problems = canary.engine_checks(engine, _label(backgroundFacts=["keynote on tariffs"]))
    assert checks["role_present"] is False
    assert checks["background_facts"] is False
    assert checks["no_forbidden_facts"] is False
    assert "engine: 1 forbidden facts present" in problems
    # Problems never echo label text.
    assert not any("Pastry" in problem or "tariffs" in problem for problem in problems)


def test_engine_checks_for_a_hedged_label():
    label = _label(hedged=True, identityTerms=["Saltmarsh Ferries"], role=None, backgroundFacts=[])
    checks, _ = canary.engine_checks(HEDGED_ENGINE, label)
    assert checks["right_person"] is True
    assert checks["role_present"] is None
    checks, _ = canary.engine_checks(CONFIRMED_ENGINE, label)
    assert checks["right_person"] is False


def test_engine_output_without_a_person_block_fails_every_engine_check():
    checks, problems = canary.engine_checks("# nothing here\n", _label())
    assert set(checks.values()) == {False}
    assert problems == ["engine output has no Person Profile block"]


def test_prose_checks_pass_for_a_good_confirmed_report():
    checks, problems = canary.prose_checks(CONFIRMED_REPORT, _label(pastRole="Brindle Insurance Group"), CONFIRMED_ENGINE)
    assert problems == []
    assert checks["bio_lead"] and checks["hedge_wording"] and checks["matched_past_role"]
    assert checks["no_unverified_role"] and checks["quiet_rule"]


def test_prose_quiet_needs_engine_proof():
    unread = CONFIRMED_ENGINE.replace("checked, posts read.", "checked.")
    checks, _problems = canary.prose_checks(CONFIRMED_REPORT, _label(), unread)
    assert checks["quiet_rule"] is False
    checks, _ = canary.prose_checks(CONFIRMED_REPORT, _label(), None)
    assert checks["quiet_rule"] is False
    calm = CONFIRMED_REPORT.replace("Quiet month: no", "No")
    checks, _ = canary.prose_checks(calm, _label(), None)
    assert checks["quiet_rule"] is True


def test_prose_quiet_is_not_supported_after_a_timeout_or_with_feed_posts_in_the_window():
    timed_out = CONFIRMED_ENGINE.replace(
        "checked, posts read.",
        "checked, posts read. The person lookups timed out before finishing, so some were not fully checked.",
    )
    assert timed_out != CONFIRMED_ENGINE
    checks, _ = canary.prose_checks(CONFIRMED_REPORT, _label(), timed_out)
    assert checks["quiet_rule"] is False
    with_feed = CONFIRMED_ENGINE.replace(
        "\n## Ranked evidence", "- Posts from Corvel Notes in this window:\n\n## Ranked evidence", 1,
    )
    checks, _ = canary.prose_checks(CONFIRMED_REPORT, _label(), with_feed)
    assert checks["quiet_rule"] is False


def test_prose_flags_missing_lead_hedge_and_unverified_role_claims():
    report = "# Ilse Tamberg\n\nIlse Tamberg's role could not be verified. She may work in forecasting.\n"
    checks, _problems = canary.prose_checks(report, _label(), CONFIRMED_ENGINE)
    assert checks["bio_lead"] is False
    assert checks["no_unverified_role"] is False

    hedged_label = _label(hedged=True, role=None)
    checks, _ = canary.prose_checks("**Ilse Tamberg** runs forecasting.\n", hedged_label, None)
    assert checks["hedge_wording"] is False
    checks, _ = canary.prose_checks(
        "**Ilse Tamberg is a likely match, not confirmed: Head of Forecasting.**\n", hedged_label, None,
    )
    assert checks["hedge_wording"] is True
    checks, _ = canary.prose_checks("**This is likely match, not confirmed.**\n", _label(), None)
    assert checks["hedge_wording"] is False


def test_missing_saved_files_are_failures_not_crashes(tmp_path, no_subprocess):
    engine_dir, report_dir = _dirs(tmp_path)
    result = canary.grade_case(1, _case(), engine_dir=engine_dir, report_dir=report_dir)
    assert result.problems == ["engine: no saved output for this case", "prose: no saved report for this case"]


def test_live_runs_the_engine_once_per_case_and_saves_its_output(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-pass")
    done = subprocess.CompletedProcess(args=[], returncode=0, stdout=CONFIRMED_ENGINE, stderr="")
    run = mock.Mock(return_value=done)
    monkeypatch.setattr(canary.subprocess, "run", run)
    engine_dir = tmp_path / "engine"

    result = canary.grade_case(
        1, _case(), engine_dir=engine_dir, report_dir=None, live=True, linkedin_opt_in=True,
    )

    assert result.passed, result.problems
    command = run.call_args.args[0]
    assert command[2] == "Ilse Tamberg"
    assert "--person" in command
    env = run.call_args.kwargs["env"]
    assert "ANTHROPIC_API_KEY" not in env
    assert "linkedin" in env["INCLUDE_SOURCES"].split(",")
    assert (engine_dir / "case-a.md").read_text(encoding="utf-8") == CONFIRMED_ENGINE


def test_live_flags_come_from_the_case():
    case = _case(organization="Corvel Analytics", email="ilse@corvel.example")
    assert canary.engine_flags(case) == ["--employer=Corvel Analytics", "--email=ilse@corvel.example"]
    case["flags"] = {"employer": "Corvel Analytics", "linkedin_candidate": "https://www.linkedin.com/in/x"}
    assert canary.engine_flags(case) == [
        "--employer=Corvel Analytics", "--linkedin-candidate=https://www.linkedin.com/in/x",
    ]


@pytest.mark.parametrize("argv", [
    ["--live"],
    ["--report-dir", "x", "--linkedin-opt-in"],
    [],
])
def test_bad_flag_combinations_exit_2(argv, tmp_path, no_subprocess):
    cases = _write_cases(tmp_path, [_case()])
    assert canary.main(["--cases", str(cases), *argv]) == 2


def test_unreadable_case_file_exits_2(tmp_path, capsys):
    assert canary.main(["--cases", str(tmp_path / "missing.json"), "--report-dir", str(tmp_path)]) == 2
    assert "case file not found" in capsys.readouterr().err
