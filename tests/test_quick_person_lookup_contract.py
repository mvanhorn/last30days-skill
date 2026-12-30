"""Person-topic handle checks agree with the --quick lookup skips (#1928).

Steps 0.5 and 0.5b skip the X and GitHub lookups at --quick depth, and the
engine's own X handle check exempts quick runs. Every instruction that
requires both handles must carry the same exemption, or a quick person run
gets contradictory orders: redo the skipped lookups, or stop without them.
"""

import re

from tests.skill_contract import reference_text, root_text


REQUIREMENT = re.compile(r"\bMUST\b|\bMINIMUM\b|\bresolve\b")


def _paragraphs(text):
    """Blank-line separated blocks; flag tables start with a pipe and list, not require."""
    return [block for block in re.split(r"\n\s*\n", text) if block.strip()]


def _section(text, heading):
    start = text.index(heading)
    return text[start:text.index("\n### ", start + len(heading))]


def test_both_lookup_steps_skip_at_quick_depth():
    runbook = reference_text("research-runbook")
    for heading in ("### Section A: Resolve X Handles", "### Step 0.5b:"):
        section = _section(runbook, heading)
        skips = section.split("**Skip this step if:**", 1)[1]
        assert "- Using `--quick` depth" in skips, heading


def test_every_check_requiring_both_handles_exempts_quick_runs():
    documents = {"SKILL.md": root_text(), "research-runbook": reference_text("research-runbook")}
    checked = 0
    for name, text in documents.items():
        for block in _paragraphs(text):
            if "--x-handle" not in block or "--github-user" not in block:
                continue
            if block.lstrip().startswith("|") or not REQUIREMENT.search(block):
                continue
            checked += 1
            assert "above `--quick`" in block, f"{name}: {block[:120]}"
    assert checked >= 3


def test_quick_exemption_keeps_subreddits_required():
    flag_check = next(
        block for block in _paragraphs(reference_text("research-runbook"))
        if block.startswith("**Checkpoint before running the engine:**")
    )
    assert flag_check.index("`--subreddits`") < flag_check.index("above `--quick`")
    assert "pass only handles the user gave" in flag_check

    item = next(line for line in root_text().splitlines() if line.startswith("9. For person topics"))
    assert item.index("`--subreddits`") < item.index("above `--quick`")
    assert "a skip is not a missing account" in item


def test_research_execution_passes_x_handle_only_when_resolved_or_given():
    runbook = reference_text("research-runbook")
    research = runbook[runbook.index("## Research Execution"):]
    assert "include `--x-handle={RESOLVED_HANDLE}` in the command" not in research
    assert "include `--x-handle={RESOLVED_HANDLE}` when Step 0.5 ran or the user gave a handle" in research
