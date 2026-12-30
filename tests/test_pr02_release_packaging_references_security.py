"""Security regression tests for PR02 (HIGH-223, HIGH-224, HIGH-225, HIGH-226).

Covers:
- HIGH-223: Literal stdin for host evidence and private temporary files for X.
- HIGH-224: Quoted heredoc capture and `--` / `=` separation preventing shell
  command substitution and flag injection in followups.md and library-queue.md.
- HIGH-225: Release workflow tag validation, refs/tags/ checkout pinning,
  lockstep manifest verification, and zizmor-safe env handling in release.yml.
- HIGH-226: Secret/cache exclusions and non-runtime script parity across
  .skillignore, .clawhubignore, and skills/last30days/.skillignore.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.skill_contract import reference_text

ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "skills" / "last30days"
REFERENCES_DIR = SKILL_ROOT / "references"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"


def _ignore_entries(path: Path) -> set[str]:
    return {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def _extract_bash_blocks(markdown: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", markdown, re.DOTALL)


def _assert_run_blocks_indented(text: str, *, label: str) -> None:
    in_run = False
    run_indent = 0
    for lineno, line in enumerate(text.splitlines(), 1):
        match = re.match(r"^(\s*)run:\s*\|\s*$", line)
        if match:
            in_run = True
            run_indent = len(match.group(1))
            continue
        if not in_run or not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent > run_indent:
            continue
        looks_like_yaml = bool(
            re.match(r"^\s*(- )?[A-Za-z_][\w-]*\s*:", line)
            or re.match(r"^\s*-\s+\S", line)
            or re.match(r"^\s+#", line)
        )
        if indent == 0 or not looks_like_yaml:
            raise AssertionError(
                f"{label}:{lineno} under-indented inside run: | "
                f"(indent={indent}, run_indent={run_indent}): {line!r}"
            )
        in_run = False


# ---------------------------------------------------------------------------
# HIGH-223: Private mktemp dir + noclobber + cleanup for host thread envelopes
# ---------------------------------------------------------------------------


def test_no_predictable_tmp_envelope_paths_in_references() -> None:
    for path in sorted(REFERENCES_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        assert "/tmp/l30d-threads.json" not in text, path.name
        assert "/tmp/l30d-shortform.json" not in text, path.name


@pytest.mark.parametrize("order", ["stdin_only", "x_then_stdin", "stdin_then_x"])
def test_host_evidence_command_keeps_json_literal_and_cleans_only_its_own_files(
    tmp_path: Path, order: str,
) -> None:
    runbook = reference_text("research-runbook")
    command, = [block for block in _extract_bash_blocks(runbook) if "<<'INPUT_EOF'" in block]
    topic = "Baker's $HOME and `printf quoted` — 東京"
    plan = {"intent": "product", "topic": topic}
    thread_url = "https://www.reddit.com/r/python/comments/abc123/test_post/"
    post_url = "https://www.instagram.com/p/ABC123/"
    command = (command.replace("{QUERY_PLAN_JSON_FROM_STEP_0.75}", json.dumps(plan))
               .replace('"{TOPIC}"', json.dumps(topic))
               .replace("{THREAD_URL}", thread_url).replace("{POST_URL}", post_url))
    grok = (_extract_bash_blocks(reference_text("grok-bot-x"))[0]
            .replace("{X_POSTS_NONCE}", "Zy98Xw76Vu54")
            .replace("{X_POSTS_ENVELOPE_JSON}", json.dumps(
                {"schema": "last30days-x-posts/1", "topic": topic, "calls": []})))
    grok += '\ntest -f "$X_POSTS_FILE"\n'
    snippets = {"stdin_only": [command], "x_then_stdin": [grok, command],
                "stdin_then_x": [command, grok]}

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "last30days.py").write_text(
        'import json, sys\nprint(json.dumps([sys.argv[1:], json.load(sys.stdin)]))\n',
        encoding="utf-8",
    )
    work = tmp_path / "temp"
    work.mkdir()
    keep = tmp_path / "preexisting"
    keep.mkdir()
    (keep / "sentinel").write_text("keep", encoding="utf-8")
    shell_file = tmp_path / "host.sh"
    shell_file.write_text("set -euo pipefail\nset -o noclobber\n" + "\n".join(snippets[order]),
                          encoding="utf-8", newline="\n")
    env = {
        **os.environ, "SKILL_DIR": tmp_path.as_posix(),
        "LAST30DAYS_PYTHON": Path(sys.executable).as_posix(), "RESEARCH_TOPIC": topic,
        "LAST30DAYS_MEMORY_DIR": "", "TMPDIR": work.as_posix(),
        "X_POSTS_DIR": keep.as_posix(), "REDDIT_THREADS_DIR": keep.as_posix(),
        "_L30D_TMP_DIR": keep.as_posix(), "_L30D_TMP_PID": "1",
    }
    result = subprocess.run([shutil.which("bash") or "bash", "--noprofile", "--norc", shell_file.as_posix()],
                            capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    argv, payload = json.loads(result.stdout)
    assert argv[0] == topic
    for flag in ("--plan", "--reddit-threads", "--shortform-urls"):
        assert argv[argv.index(flag) + 1] == "-"
    assert payload == {
        "plan": plan,
        "reddit_threads": {"schema": "last30days-reddit-threads/1", "topic": topic,
                           "threads": [{"url": thread_url}]},
        "shortform_urls": {"schema": "last30days-shortform-urls/1", "topic": topic,
                           "urls": [{"url": post_url}]},
    }
    assert (keep / "sentinel").read_text(encoding="utf-8") == "keep"
    assert list(work.iterdir()) == []


# ---------------------------------------------------------------------------
# HIGH-224: Quoted heredoc + `--`/`=` separation in followups & library-queue
# ---------------------------------------------------------------------------


def test_followups_and_library_queue_eliminate_double_quoted_untrusted_interpolation() -> None:
    followups = reference_text("followups")
    library_queue = reference_text("library-queue")

    assert '--drill "<their target>"' not in followups
    assert 'queue cover "<topic name>"' not in followups
    assert 'queue cover "<topic name>"' not in library_queue
    assert 'library search "${LIBRARY_QUERY}"' not in library_queue

    assert "IFS= read -r -d '' DRILL_TARGET <<'TARGET_EOF' || true" in followups
    assert '--drill="$DRILL_TARGET"' in followups
    assert "IFS= read -r -d '' TOPIC_NAME <<'TOPIC_EOF' || true" in followups
    assert '--save-dir="${LAST30DAYS_MEMORY_DIR}" -- queue cover "$TOPIC_NAME"' in followups

    assert "IFS= read -r -d '' LIBRARY_QUERY <<'QUERY_EOF' || true" in library_queue
    assert '--save-dir="${LAST30DAYS_MEMORY_DIR}" -- library search "$LIBRARY_QUERY"' in library_queue
    assert "IFS= read -r -d '' TOPIC_NAME <<'TOPIC_EOF' || true" in library_queue
    assert '--save-dir="${LAST30DAYS_MEMORY_DIR}" -- queue cover "$TOPIC_NAME"' in library_queue


def test_followups_and_library_queue_snippets_block_shell_and_flag_injection(
    tmp_path: Path,
) -> None:
    probe_skill = tmp_path / "skill"
    probe_scripts = probe_skill / "scripts"
    probe_scripts.mkdir(parents=True)
    (probe_scripts / "last30days.py").write_text(
        "import json, sys\n"
        f"sys.path.insert(0, {str(SKILL_ROOT / 'scripts')!r})\n"
        "import last30days as cli\n"
        "args, extra = cli.build_parser().parse_known_args(sys.argv[1:])\n"
        "print(json.dumps({'topic': args.topic, 'drill': args.drill, "
        "'followup_topic': args.followup_topic, 'followup_run': args.followup_run, "
        "'save_dir': args.save_dir, 'extra': extra}))\n",
        encoding="utf-8",
    )

    canary = tmp_path / "injected"
    hostile = f"--mock $(touch {canary}) `touch {canary}` $HOME 'single' \"double\""
    env = {
        **os.environ,
        "LAST30DAYS_PYTHON": sys.executable,
        "SKILL_DIR": str(probe_skill),
        "LAST30DAYS_MEMORY_DIR": str(tmp_path / "memory"),
        "FOLLOWUP_CACHE_ID": "0123456789abcdef0123456789abcdef",
    }

    followups_blocks = _extract_bash_blocks(reference_text("followups"))
    assert len(followups_blocks) == 2

    # 1. followups.md --drill block
    drill_script = (
        followups_blocks[0]
        .replace("<their target>", hostile)
        .replace("<original topic>", hostile)
    )
    res = subprocess.run(["bash", "-euo", "pipefail", "-c", drill_script], capture_output=True, text=True, env=env, timeout=30)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not canary.exists()
    parsed = json.loads(res.stdout)
    assert parsed["drill"] == hostile
    assert parsed["followup_topic"] == hostile
    assert parsed["extra"] == []

    # 2. followups.md queue cover block
    cover_script = followups_blocks[1].replace("<topic name>", hostile)
    res = subprocess.run(["bash", "-euo", "pipefail", "-c", cover_script], capture_output=True, text=True, env=env, timeout=30)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not canary.exists()
    parsed = json.loads(res.stdout)
    assert parsed["topic"] == ["queue", "cover", hostile]
    assert parsed["save_dir"] == str(tmp_path / "memory")
    assert parsed["extra"] == []

    # 3. library-queue.md library search & queue cover blocks
    lq_blocks = _extract_bash_blocks(reference_text("library-queue"))
    search_block = next(b for b in lq_blocks if "library search" in b)
    lq_cover_block = next(b for b in lq_blocks if "queue cover" in b)

    res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", search_block.replace("<query>", hostile)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert not canary.exists()
    parsed = json.loads(res.stdout)
    assert parsed["topic"] == ["library", "search", hostile]
    assert parsed["save_dir"] == str(tmp_path / "memory")
    assert parsed["extra"] == []

    res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", lq_cover_block.replace("<topic name>", hostile)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert not canary.exists()
    parsed = json.loads(res.stdout)
    assert parsed["topic"] == ["queue", "cover", hostile]
    assert parsed["save_dir"] == str(tmp_path / "memory")
    assert parsed["extra"] == []


# ---------------------------------------------------------------------------
# HIGH-225: Release workflow tag validation, refs/tags/ pin & zizmor hygiene
# ---------------------------------------------------------------------------


def test_release_workflow_structure_permissions_pinning_and_zizmor_safety() -> None:
    text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    _assert_run_blocks_indented(text, label=str(RELEASE_WORKFLOW))
    workflow = yaml.safe_load(text)

    assert workflow.get("permissions") == {}
    assert "env" not in workflow, "Untrusted RELEASE_TAG must not be exported workflow-wide"

    jobs = workflow["jobs"]
    assert "validate" in jobs
    validate_job = jobs["validate"]
    assert validate_job["permissions"] == {"contents": "read"}
    assert set(validate_job.get("outputs", {}).keys()) >= {"tag", "version", "commit"}

    for gated_job in ("build-skill", "build-mcpb", "build-rust-core"):
        needs = jobs[gated_job].get("needs")
        needs_list = [needs] if isinstance(needs, str) else list(needs or [])
        assert "validate" in needs_list, f"{gated_job} must depend on validate"

    release_needs = jobs["release"].get("needs") or []
    assert {"validate", "build-skill", "build-mcpb", "build-rust-core"} <= set(release_needs)

    checkout_count = 0
    for job_name, job in jobs.items():
        for step in job.get("steps", []):
            if "uses" in step:
                ref = step["uses"]
                _, _, sha = ref.partition("@")
                assert len(sha) == 40 and all(c in "0123456789abcdef" for c in sha), (
                    f"{job_name}: unpinned action {ref}"
                )
                if ref.startswith("actions/checkout@"):
                    checkout_count += 1
                    with_cfg = step.get("with") or {}
                    assert with_cfg.get("persist-credentials") is False
                    checkout_ref = str(with_cfg.get("ref", ""))
                    assert checkout_ref.startswith("refs/tags/${{"), (
                        f"{job_name}: checkout ref must pin refs/tags/, got {checkout_ref!r}"
                    )
            if "run" in step:
                run_body = step["run"]
                assert "${{" not in run_body, (
                    f"{job_name}/{step.get('name')}: never inline GitHub expressions in run:"
                )

    assert checkout_count == 5

    on_cfg = workflow.get("on", workflow.get(True))
    assert "workflow_call" in on_cfg
    assert "tag" in on_cfg["workflow_call"]["inputs"]
    format_step = next(s for s in jobs["validate"]["steps"] if s.get("id") == "format")
    assert format_step["env"]["RAW_RELEASE_TAG"] == "${{ inputs.tag || github.ref_name }}"

    rust_matrix = jobs["build-rust-core"]["strategy"]["matrix"]["include"]
    macos_entries = [row for row in rust_matrix if row["runner"] == "macos-latest"]
    assert len(macos_entries) == 1
    assert "darwin-arm64:aarch64-apple-darwin" in macos_entries[0]["targets"]
    assert "darwin-amd64:x86_64-apple-darwin" in macos_entries[0]["targets"]

    release_steps = jobs["release"]["steps"]
    assert any(
        "prepare_release.py --extract-notes" in s.get("run", "") for s in release_steps
    )
    notes_step = next(
        s for s in release_steps if "--extract-notes" in s.get("run", "")
    )
    downloads = notes_step["run"].split("<<'DOWNLOADS'\n")[1].split("\nDOWNLOADS")[0]
    assert "## Which file do I need?" in downloads
    assert "`last30days-core-windows-amd64.exe`: a helper program, not an installer" in downloads
    create_release_step = next(
        s for s in release_steps if s.get("name") == "Create GitHub release"
    )
    assert '--notes-file "${RUNNER_TEMP}/release-notes.md"' in create_release_step["run"]
    assert "--generate-notes" not in create_release_step["run"]

    mcpb_build_step = next(
        s for s in jobs["build-mcpb"]["steps"] if s.get("name") == "Build MCP binary"
    )
    assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in mcpb_build_step["run"]


@pytest.mark.parametrize(
    "raw_tag,expected_ok",
    [
        ("v4.6.0", True),
        ("v0.0.1", True),
        ("v12.34.56", True),
        ("", False),
        ("4.6.0", False),
        ("main", False),
        ("48385610", False),
        ("refs/tags/v4.6.0", False),
        ("v4.6.0 -extldflags=-Wl,--evil", False),
        ("v4.6.0 -X main.Version=pwn", False),
        ("v4.6.0$(id)", False),
        ("v4.6.0;id", False),
        ("v4.6.0`id`", False),
        ('v4.6.0"quoted', False),
        ("v4.6.0..main", False),
        ("v4.6.0\nv4.6.1", False),
    ],
)
def test_release_workflow_tag_format_step_executes_strict_validation(
    tmp_path: Path, raw_tag: str, expected_ok: bool
) -> None:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    step = next(
        s for s in workflow["jobs"]["validate"]["steps"] if s.get("id") == "format"
    )
    gh_output = tmp_path / "github_output"
    gh_output.write_text("", encoding="utf-8")

    result = subprocess.run(
        ["bash", "-c", step["run"]],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "RAW_RELEASE_TAG": raw_tag,
            "GITHUB_OUTPUT": str(gh_output),
        },
        timeout=15,
    )
    if expected_ok:
        assert result.returncode == 0, result.stdout + result.stderr
        output = gh_output.read_text(encoding="utf-8")
        assert f"tag={raw_tag}\n" in output
        assert f"version={raw_tag[1:]}\n" in output
    else:
        assert result.returncode != 0, f"Expected rejection for {raw_tag!r}"
        assert gh_output.read_text(encoding="utf-8") == ""


def test_release_workflow_verify_step_checks_git_tag_and_manifest_versions(
    tmp_path: Path,
) -> None:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    step = next(
        s for s in workflow["jobs"]["validate"]["steps"] if s.get("id") == "verify"
    )

    repo = tmp_path / "repo"
    (repo / ".github" / "scripts").mkdir(parents=True)
    (repo / "mcp").mkdir()
    shutil.copy2(
        ROOT / ".github" / "scripts" / "read_manifest_version.py",
        repo / ".github" / "scripts" / "read_manifest_version.py",
    )
    (repo / "pyproject.toml").write_text('[project]\nversion = "4.6.0"\n', encoding="utf-8")
    (repo / "mcp" / "manifest.json").write_text(
        json.dumps({"manifest_version": "0.3", "version": "4.6.0"}) + "\n",
        encoding="utf-8",
    )

    git_env = {
        **os.environ,
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    for cmd in (
        ["git", "-c", "init.templateDir=", "init", "-q"],
        ["git", "add", "."],
        [
            "git",
            "-c", "user.name=Test",
            "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false",
            "commit", "-qm", "Initial",
        ],
    ):
        subprocess.run(cmd, cwd=repo, env=git_env, check=True)

    def run_verify(tag: str, version: str) -> tuple[int, str, str]:
        gh_out = tmp_path / f"out-{tag}-{version}"
        gh_out.write_text("", encoding="utf-8")
        proc = subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=repo,
            capture_output=True,
            text=True,
            env={
                **git_env,
                "RELEASE_TAG": tag,
                "RELEASE_VERSION": version,
                "GITHUB_OUTPUT": str(gh_out),
            },
            timeout=15,
        )
        return proc.returncode, proc.stdout + proc.stderr, gh_out.read_text(encoding="utf-8")

    # 1. Missing git tag (even if a branch with that name exists) -> must fail.
    subprocess.run(["git", "branch", "v4.6.0"], cwd=repo, env=git_env, check=True)
    rc, _, _ = run_verify("v4.6.0", "4.6.0")
    assert rc != 0

    # 2. Real git tag matching both manifests -> passes and emits commit SHA.
    subprocess.run(
        [
            "git",
            "-c", "user.name=Test",
            "-c", "user.email=test@example.invalid",
            "-c", "tag.gpgSign=false",
            "tag", "-a", "v4.6.0", "-m", "Release v4.6.0",
        ],
        cwd=repo,
        env=git_env,
        check=True,
    )
    rc, msg, out = run_verify("v4.6.0", "4.6.0")
    assert rc == 0, msg
    assert "tag=v4.6.0\n" in out
    assert "version=4.6.0\n" in out
    assert re.search(r"^commit=[0-9a-f]{40}$", out, re.MULTILINE)

    # 3. mcp/manifest.json version mismatch -> fails.
    (repo / "mcp" / "manifest.json").write_text(
        json.dumps({"manifest_version": "0.3", "version": "4.5.0"}) + "\n",
        encoding="utf-8",
    )
    rc, msg, _ = run_verify("v4.6.0", "4.6.0")
    assert rc != 0 and "mcp/manifest.json" in msg

    # 4. pyproject.toml version mismatch -> fails.
    (repo / "mcp" / "manifest.json").write_text(
        json.dumps({"manifest_version": "0.3", "version": "4.6.0"}) + "\n",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text('[project]\nversion = "4.5.0"\n', encoding="utf-8")
    rc, msg, _ = run_verify("v4.6.0", "4.6.0")
    assert rc != 0 and "pyproject.toml" in msg


# ---------------------------------------------------------------------------
# HIGH-226: Packaging / scanner ignore files exclude secrets & stay in parity
# ---------------------------------------------------------------------------


def test_all_ignore_files_exclude_secrets_keys_and_caches() -> None:
    required_secrets = {".env", ".env.*", ".claude/", "*.pem", "*.key", "__pycache__/", "*.pyc"}
    for path in (
        ROOT / ".skillignore",
        ROOT / ".clawhubignore",
        SKILL_ROOT / ".skillignore",
    ):
        entries = _ignore_entries(path)
        missing = required_secrets - entries
        assert not missing, f"{path.relative_to(ROOT)} missing secret/cache exclusions: {sorted(missing)}"


def test_root_skillignore_and_clawhubignore_stay_in_parity_with_dev_exclusions() -> None:
    skillignore = _ignore_entries(ROOT / ".skillignore")
    clawhubignore = _ignore_entries(ROOT / ".clawhubignore")
    assert skillignore == clawhubignore

    required_root = {
        ".env",
        ".env.*",
        ".claude/",
        "*.pem",
        "*.key",
        ".entire/",
        ".context/",
        ".memsearch/",
        ".pytest_cache/",
        ".worktrees/",
        ".codex-plugin/",
        ".grok-plugin/",
        "uv.lock",
        "changelog.d/",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "README.*.md",
        "skills/last30days/agents/",
        "skills/last30days/scripts/reddit_canary.py",
        "skills/last30days/scripts/x_lane_parity.py",
    }
    assert required_root <= skillignore


def test_skill_dir_skillignore_reconciles_non_runtime_scripts_and_keeps_runtime() -> None:
    root_entries = _ignore_entries(ROOT / ".skillignore")
    skill_entries = _ignore_entries(SKILL_ROOT / ".skillignore")

    root_skill_scoped = {
        entry.removeprefix("skills/last30days/")
        for entry in root_entries
        if entry.startswith("skills/last30days/")
    }
    assert root_skill_scoped <= skill_entries, (
        f"skills/last30days/.skillignore missing entries from root .skillignore: "
        f"{sorted(root_skill_scoped - skill_entries)}"
    )

    for runtime_entry in (
        "SKILL.md",
        "references/",
        "scripts/",
        "scripts/last30days.py",
        "scripts/lib/",
        "scripts/watchlist.py",
        "scripts/store.py",
        "scripts/briefing.py",
        "scripts/setup-keychain.sh",
        "scripts/setup-pass.sh",
        "scripts/lib/vendor/",
    ):
        assert runtime_entry not in skill_entries
        assert f"skills/last30days/{runtime_entry}" not in root_entries
