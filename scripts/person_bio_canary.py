#!/usr/bin/env python3
"""Grade person bios against a machine-local set of labeled real people.

The labeled cases live outside the repository, by default in
``~/.config/last30days/person-eval/cases.json``. Real names never enter the
repository, and this script prints case numbers rather than case ids unless
``--show-ids`` is passed.

Two kinds of checks run for each case:

- Engine checks read the engine's compact output for the case
  (``<engine-dir>/<id>.md``): the right person, the labeled role, the
  labeled background facts, and no forbidden facts.
- Prose checks read the final report the operator saved for the case
  (``<report-dir>/<id>.md``): an opening bio lead, hedge wording that
  matches the label, the matched past role when labeled, no claim that a
  findable person's role is unverified, and "quiet" only when the engine
  output shows LinkedIn posts were read and nothing first-party landed in
  the window.

Nothing here touches the network unless ``--live`` is passed. With
``--live`` the engine runs once per case and writes its output to
``--engine-dir``; those runs make paid provider calls. Never run in CI.

Case file shape::

    {"cases": [{"id": "...", "attendee": {"name": "...", "email": "...",
                "organization": "..."},
                "flags": {"employer": "...", "person": true},
                "label": {"findable": true, "hedged": false,
                          "identityTerms": ["..."], "role": "..." | null,
                          "backgroundFacts": ["..."], "wrongRoles": ["..."],
                          "forbiddenFacts": ["..."], "pastRole": "..."}}]}

``findable``, ``hedged``, ``identityTerms`` and ``role`` are required in
every label (``role`` may be null). The rest are optional. ``flags`` is
optional: without it a live run passes ``--employer`` from the attendee's
organization and ``--email`` from their address, or ``--person`` when
neither is known.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "skills" / "last30days" / "scripts" / "last30days.py"
DEFAULT_CASES = Path("~/.config/last30days/person-eval/cases.json")
REQUIRED_LABELS = ("findable", "hedged", "identityTerms", "role")
LIVE_TIMEOUT_SECONDS = 900
OPENING_CHARS = 600

ENGINE_CHECKS = ("right_person", "role_present", "background_facts", "no_forbidden_facts")
PROSE_CHECKS = ("bio_lead", "hedge_wording", "matched_past_role", "no_unverified_role", "quiet_rule")

_MARKDOWN_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~:])")
_TOKEN = re.compile(r"[\w']+")
_HEDGE = re.compile(r"likely match|not confirmed|not verified|matched on name only", re.IGNORECASE)
_QUIET = re.compile(r"\bquiet\b", re.IGNORECASE)
_UNVERIFIED_ROLE = re.compile(
    r"role (?:is |was |remains )?(?:unverified|unconfirmed|not verified|not confirmed"
    r"|could not be (?:verified|confirmed))"
    r"|unverified (?:current )?role"
    r"|could(?: not|n't) (?:verify|confirm) (?:their|his|her|the) (?:current )?(?:role|title|job)",
    re.IGNORECASE,
)
_PLAN_SOURCES = ["grounding"]


class CaseError(Exception):
    """A case the canary cannot grade, with a message safe to print."""


@dataclass
class CaseResult:
    number: int
    case_id: str
    checks: dict[str, bool | None] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems and all(value is not False for value in self.checks.values())


# -- loading -------------------------------------------------------------------


def load_cases(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CaseError(f"case file not found: {path}") from None
    except (OSError, ValueError) as exc:
        raise CaseError(f"case file unreadable: {type(exc).__name__}") from None
    cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(cases, list):
        raise CaseError("case file has no 'cases' list")
    return [case if isinstance(case, dict) else {} for case in cases]


def check_label(case: dict[str, Any]) -> dict[str, Any]:
    """The case's label, or CaseError naming the first problem field."""
    if not str(case.get("id") or "").strip():
        raise CaseError("case has no 'id'")
    label = case.get("label")
    if not isinstance(label, dict):
        raise CaseError("case has no 'label' object")
    for key in REQUIRED_LABELS:
        if key not in label:
            raise CaseError(f"label is missing '{key}'")
    for key in ("findable", "hedged"):
        if not isinstance(label[key], bool):
            raise CaseError(f"label '{key}' must be true or false")
    if not _strings(label["identityTerms"]):
        raise CaseError("label 'identityTerms' must be a non-empty list of strings")
    if label["role"] is not None and not (isinstance(label["role"], str) and label["role"].strip()):
        raise CaseError("label 'role' must be a string or null")
    for key in ("backgroundFacts", "wrongRoles", "forbiddenFacts", "strongestPublicIdentity"):
        if key in label and not isinstance(label[key], list):
            raise CaseError(f"label '{key}' must be a list")
    if "pastRole" in label and label["pastRole"] is not None and not isinstance(label["pastRole"], str):
        raise CaseError("label 'pastRole' must be a string or null")
    if not str((case.get("attendee") or {}).get("name") or "").strip():
        raise CaseError("attendee has no 'name'")
    return label


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


# -- text helpers --------------------------------------------------------------


def plain(text: str) -> str:
    """Rendered Markdown with the renderer's escapes removed."""
    return _MARKDOWN_ESCAPE.sub(r"\1", text or "")


def _fold(text: str) -> str:
    return " ".join(plain(text).casefold().split())


def mentions(text: str, phrase: str) -> bool:
    """True when every word of ``phrase`` appears in ``text`` as a word."""
    words = set(_TOKEN.findall(_fold(text)))
    wanted = [token for token in _TOKEN.findall(phrase.casefold()) if len(token) > 1]
    return bool(wanted) and all(token in words for token in wanted)


def contains(text: str, phrase: str) -> bool:
    return " ".join(phrase.casefold().split()) in _fold(text)


def person_block(engine_text: str) -> str:
    start = engine_text.find("## Person Profile")
    if start < 0:
        return ""
    end = engine_text.find("\n## ", start + 1)
    return engine_text[start:] if end < 0 else engine_text[start:end]


def opening(report_text: str) -> str:
    """The report's first prose, after headings, rules and blank lines."""
    lines = [
        line for line in (report_text or "").splitlines()
        if line.strip() and not line.lstrip().startswith(("#", "---", "===", ">"))
    ]
    return "\n".join(lines)[:OPENING_CHARS]


# -- checks --------------------------------------------------------------------


def engine_checks(engine_text: str, label: dict[str, Any]) -> tuple[dict[str, bool | None], list[str]]:
    checks: dict[str, bool | None] = {}
    problems: list[str] = []
    block = person_block(engine_text)
    if not block:
        return dict.fromkeys(ENGINE_CHECKS, False), ["engine output has no Person Profile block"]

    hedged_line = "Identity: not verified, matched on name only" in block
    uncertain_line = "Identity: uncertain" in block
    confirmed_line = "Identity basis:" in block
    named = any(mentions(block, term) for term in _strings(label["identityTerms"]))
    if label["hedged"]:
        right = hedged_line and named
    elif label["findable"]:
        right = confirmed_line and not uncertain_line and named
    else:
        right = (uncertain_line or "Current role" not in block)
    checks["right_person"] = right
    if not right:
        problems.append("engine: identity status or identity terms do not match the label")

    role = label["role"]
    if role is None:
        checks["role_present"] = None
    else:
        checks["role_present"] = mentions(block, role)
        if not checks["role_present"]:
            problems.append("engine: labeled role missing from the Person Profile")

    facts = _strings(label.get("backgroundFacts"))
    if not facts:
        checks["background_facts"] = None
    else:
        missing = sum(1 for fact in facts if not contains(engine_text, fact))
        checks["background_facts"] = missing == 0
        if missing:
            problems.append(f"engine: {missing} of {len(facts)} background facts missing")

    forbidden = _strings(label.get("wrongRoles")) + _strings(label.get("forbiddenFacts"))
    hits = sum(1 for fact in forbidden if contains(engine_text, fact))
    checks["no_forbidden_facts"] = hits == 0
    if hits:
        problems.append(f"engine: {hits} forbidden facts present")
    return checks, problems


def _quiet_supported(engine_text: str) -> bool:
    """The report checklist's quiet test: posts read, both counts zero, no
    timed-out lookups and no in-window feed posts listed."""
    block = plain(person_block(engine_text))
    return (
        "posts read" in block
        and "LinkedIn posts in the window: 0." in block
        and re.search(r"First-party items in the window \([^)]*\): 0\.", block) is not None
        and "lookups timed out" not in block
        and re.search(r"^- Posts from .* in this window:$", block, re.MULTILINE) is None
    )


def prose_checks(
    report_text: str, label: dict[str, Any], engine_text: str | None,
) -> tuple[dict[str, bool | None], list[str]]:
    checks: dict[str, bool | None] = {}
    problems: list[str] = []
    lead = opening(report_text)

    bio_lead = "**" in lead
    if bio_lead and label["findable"] and not label["hedged"] and label["role"]:
        bio_lead = mentions(lead, label["role"])
    checks["bio_lead"] = bio_lead
    if not bio_lead:
        problems.append("prose: no bold bio lead naming the labeled role")

    hedge = _HEDGE.search(lead) is not None
    checks["hedge_wording"] = hedge if label["hedged"] else not hedge
    if not checks["hedge_wording"]:
        problems.append(
            "prose: hedged case opens without hedge wording" if label["hedged"]
            else "prose: confirmed case opens with hedge wording"
        )

    past_role = label.get("pastRole")
    if isinstance(past_role, str) and past_role.strip():
        checks["matched_past_role"] = mentions(report_text, past_role)
        if not checks["matched_past_role"]:
            problems.append("prose: matched past role not stated")
    else:
        checks["matched_past_role"] = None

    if label["findable"] and not label["hedged"]:
        checks["no_unverified_role"] = _UNVERIFIED_ROLE.search(plain(report_text)) is None
        if not checks["no_unverified_role"]:
            problems.append("prose: claims the role is unverified for a findable person")
    else:
        checks["no_unverified_role"] = None

    if _QUIET.search(report_text or ""):
        if engine_text is None:
            checks["quiet_rule"] = False
            problems.append("prose: says quiet, and there is no engine output to support it")
        else:
            checks["quiet_rule"] = _quiet_supported(engine_text)
            if not checks["quiet_rule"]:
                problems.append("prose: says quiet without LinkedIn posts read and zero first-party items")
    else:
        checks["quiet_rule"] = True
    return checks, problems


# -- live runs -----------------------------------------------------------------


def plan_for(name: str) -> str:
    return json.dumps({
        "intent": "general", "freshness_mode": "balanced_recent", "cluster_mode": "none",
        "subqueries": [{
            "label": "primary", "search_query": name, "ranking_query": f"Who is {name} and what are they doing lately?",
            "sources": _PLAN_SOURCES, "weight": 1.0,
        }],
    })


def engine_flags(case: dict[str, Any]) -> list[str]:
    flags = case.get("flags") if isinstance(case.get("flags"), dict) else None
    attendee = case.get("attendee") or {}
    if flags is None:
        flags = {}
        if str(attendee.get("organization") or "").strip():
            flags["employer"] = attendee["organization"].strip()
        if str(attendee.get("email") or "").strip():
            flags["email"] = attendee["email"].strip()
        if not flags:
            flags["person"] = True
    out: list[str] = []
    for key in ("employer", "linkedin", "linkedin_candidate", "email"):
        value = flags.get(key)
        if isinstance(value, str) and value.strip():
            out.append(f"--{key.replace('_', '-')}={value.strip()}")
    if flags.get("person") is True:
        out.append("--person")
    return out


def live_command(case: dict[str, Any]) -> list[str]:
    name = str(case["attendee"]["name"]).strip()
    return [sys.executable, str(ENGINE), name, "--emit=compact", f"--plan={plan_for(name)}", *engine_flags(case)]


def live_env(linkedin_opt_in: bool) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    if linkedin_opt_in:
        include = [part for part in env.get("INCLUDE_SOURCES", "").split(",") if part.strip()]
        if "linkedin" not in include:
            include.append("linkedin")
        env["INCLUDE_SOURCES"] = ",".join(include)
    return env


def run_live(case: dict[str, Any], engine_dir: Path, *, linkedin_opt_in: bool) -> str | None:
    """Run the engine for one case and save its output; None on failure."""
    engine_dir.mkdir(parents=True, exist_ok=True)
    try:
        done = subprocess.run(
            live_command(case), cwd=ROOT, env=live_env(linkedin_opt_in), capture_output=True,
            text=True, timeout=LIVE_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not done.stdout.strip():
        return None
    target = engine_dir / f"{case['id']}.md"
    target.write_text(done.stdout, encoding="utf-8")
    target.chmod(0o600)
    return done.stdout


# -- grading -------------------------------------------------------------------


def _read(directory: Path | None, case_id: str) -> str | None:
    if directory is None:
        return None
    path = directory.expanduser() / f"{case_id}.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def grade_case(
    number: int, case: dict[str, Any], *, engine_dir: Path | None, report_dir: Path | None,
    live: bool = False, linkedin_opt_in: bool = False,
) -> CaseResult:
    result = CaseResult(number=number, case_id=str(case.get("id") or ""))
    try:
        label = check_label(case)
    except CaseError as exc:
        result.problems.append(str(exc))
        return result

    engine_text = None
    if live and engine_dir is not None:
        engine_text = run_live(case, engine_dir.expanduser(), linkedin_opt_in=linkedin_opt_in)
        if engine_text is None:
            result.problems.append("engine: live run failed or printed nothing")
    else:
        engine_text = _read(engine_dir, result.case_id)

    if engine_text is not None:
        checks, problems = engine_checks(engine_text, label)
        result.checks.update(checks)
        result.problems += problems
    elif engine_dir is not None and not live:
        result.problems.append("engine: no saved output for this case")

    if report_dir is not None:
        report_text = _read(report_dir, result.case_id)
        if report_text is None:
            result.problems.append("prose: no saved report for this case")
        else:
            checks, problems = prose_checks(report_text, label, engine_text)
            result.checks.update(checks)
            result.problems += problems
    return result


def _mark(value: bool | None) -> str:
    return "-" if value is None else ("ok" if value else "FAIL")


def format_table(results: list[CaseResult], *, show_ids: bool) -> str:
    names = [check for check in (*ENGINE_CHECKS, *PROSE_CHECKS) if any(check in r.checks for r in results)]
    headers = ["case", *names, "result"]
    rows = [
        [r.case_id if show_ids else f"case {r.number}", *(_mark(r.checks.get(n)) if n in r.checks else "" for n in names),
         "pass" if r.passed else "FAIL"]
        for r in results
    ]
    widths = [max(len(str(row[i])) for row in [headers, *rows]) for i in range(len(headers))]
    lines = [" | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))]
    lines.append("-+-".join("-" * width for width in widths))
    lines += [" | ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)) for row in rows]
    passed = sum(r.passed for r in results)
    lines.append(f"\n{passed} of {len(results)} cases pass")
    for r in results:
        for problem in r.problems:
            lines.append(f"{r.case_id if show_ids else f'case {r.number}'}: {problem}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="Labeled case file (default: %(default)s)")
    parser.add_argument("--engine-dir", type=Path, help="Directory of engine outputs, <id>.md per case")
    parser.add_argument("--report-dir", type=Path, help="Directory of final reports, <id>.md per case")
    parser.add_argument(
        "--live", action="store_true",
        help="Run the engine once per case (paid provider calls) and save each output to --engine-dir",
    )
    parser.add_argument(
        "--linkedin-opt-in", action="store_true",
        help="With --live, add linkedin to INCLUDE_SOURCES so paid LinkedIn person reads may run",
    )
    parser.add_argument("--only", action="append", default=[], help="Grade only this case id (repeatable)")
    parser.add_argument("--show-ids", action="store_true", help="Print case ids instead of case numbers")
    parser.add_argument("--json", action="store_true", help="Print results as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.live and args.engine_dir is None:
        print("error: --live needs --engine-dir to save engine output in", file=sys.stderr)
        return 2
    if args.linkedin_opt_in and not args.live:
        print("error: --linkedin-opt-in applies only to --live runs", file=sys.stderr)
        return 2
    if args.engine_dir is None and args.report_dir is None:
        print("error: pass --engine-dir, --report-dir, or both", file=sys.stderr)
        return 2
    try:
        cases = load_cases(args.cases)
    except CaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    selected = [
        (number, case) for number, case in enumerate(cases, 1)
        if not args.only or str(case.get("id") or "") in args.only
    ]
    results = [
        grade_case(
            number, case, engine_dir=args.engine_dir, report_dir=args.report_dir,
            live=args.live, linkedin_opt_in=args.linkedin_opt_in,
        )
        for number, case in selected
    ]
    if args.json:
        print(json.dumps([
            {"case": r.case_id if args.show_ids else r.number, "passed": r.passed,
             "checks": r.checks, "problems": r.problems}
            for r in results
        ], indent=2))
    else:
        print(format_table(results, show_ids=args.show_ids))
    return 0 if results and all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
