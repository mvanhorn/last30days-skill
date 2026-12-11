"""The loaded root routes to bounded instructions that survive distribution."""

import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

import pytest
import yaml

from tests.skill_contract import (
    ROUTES, SKILL_ROOT, STANDARD_CONDITIONS, reference_text, root_text, routing_table,
)


ROOT = SKILL_ROOT.parents[1]
BUILDER = Path("scripts/build_skill.py")
BUILD_COMMAND = [sys.executable, "-I", str(BUILDER)]


def copy_builder(checkout):
    target = checkout / BUILDER
    target.parent.mkdir(exist_ok=True)
    shutil.copy2(ROOT / BUILDER, target)


def test_every_reference_has_the_correct_conditional_load_gate():
    assert routing_table() == ROUTES
    for names in ROUTES.values():
        for name in names:
            assert reference_text(name).strip(), f"empty runtime reference: {name}"


def test_core_and_standard_research_fit_the_read_budget():
    core = (SKILL_ROOT / "SKILL.md").read_bytes()
    assert len(core.splitlines()) <= 500, "root skill exceeds the 500-line read budget"
    assert len(core) <= 32_000, "root skill exceeds the 32,000-byte read budget"
    routes = routing_table()
    assert routes == ROUTES, "classify new routes before measuring the standard path"
    standard = {name for condition in STANDARD_CONDITIONS for name in routes[condition]}
    assert standard == {"runtime", "research-runbook", "synthesis"}
    total = len(core) + sum(len(reference_text(name).encode("utf-8")) for name in standard)
    assert total <= 180_000, f"standard configured research path loads {total} bytes"


def test_configured_user_without_global_marker_has_a_bounded_setup_check():
    core = root_text()
    gate = core.split("**FIRST-RUN GATE", 1)[1].split("**Onboarding consent", 1)[0]
    assert 'grep -q "SETUP_COMPLETE=true" ~/.config/last30days/.env' in gate
    assert "FIRST_RUN_DETECTED" in gate
    assert "read the setup-wizard reference" in gate
    setup = reference_text("setup-wizard")
    assert "Skip Step 0" in setup.split("## Step 0: First-Run Setup Wizard", 1)[0]

    names = {"runtime", "setup-wizard", "research-runbook", "synthesis"}
    total = len((SKILL_ROOT / "SKILL.md").read_bytes()) + sum(
        len(reference_text(name).encode("utf-8")) for name in names
    )
    assert total <= 191_500, f"configured path without a global marker loads {total} bytes"


def test_existing_users_can_load_repair_without_restarting_onboarding():
    condition = "Source repair requested or indicated by doctor"
    assert routing_table().get(condition) == ("setup-wizard",)
    assert condition not in STANDARD_CONDITIONS
    setup = reference_text("setup-wizard")
    entry = setup.split("## Step 0: First-Run Setup Wizard", 1)[0]
    assert "including when `SETUP_COMPLETE=true`" in entry
    assert "go directly to the applicable **Manual Setup Guide** subsection" in entry
    assert "Skip Step 0" in entry
    assert "do not write `SETUP_COMPLETE=true`" in entry
    assert "do not start research unless it was requested" in entry
    assert "explicit browser-cookie consent" in entry
    assert "Existing authorization still applies" in entry
    assert "a refusal, skip, or no answer is not consent" in entry
    assert "only **X on a Grok Bot (repair)**" in entry
    assert "never read a browser session or use the Linux / Mac mini repair" in entry


def test_doctor_routes_host_specific_repairs_without_authorizing_them():
    runbook = reference_text("research-runbook")
    doctor = runbook.split("**Doctor health check:**", 1)[1].split(
        "**Grok session expiry handling:**", 1,
    )[0]
    assert "Source repair requested or indicated by doctor" in doctor
    assert "read `references/setup-wizard.md` in full" in doctor
    assert "A doctor result is not authorization" in doctor
    assert "For a health-check-only request, relay the audit and repair guidance, then stop" in doctor


def test_selected_references_are_read_fully_without_loading_every_mode():
    core = root_text()
    bootstrap = core.split("## Bootstrap and file reads", 1)[1].split("## Reference routing", 1)[0]
    assert "Read only references whose conditions apply" in bootstrap
    assert "Read each selected reference in full before its phase" in bootstrap
    assert "Do not recursively read every reference" in bootstrap
    assert "continue bounded reads until the entire selected reference is loaded" in bootstrap
    assert "missing or unreadable" in bootstrap
    assert "stop before the affected command/output" in bootstrap
    for line in core.splitlines():
        if line.lower().startswith(("read all references", "always read every reference")):
            pytest.fail(f"unconditional reference loading defeats disclosure: {line}")


def test_paths_stay_bound_to_the_loaded_root_across_hosts():
    core = root_text()
    bootstrap = core.split("## Bootstrap and file reads", 1)[1].split("## Reference routing", 1)[0]
    assert "root SKILL.md actually loaded by the host" in bootstrap
    assert "Never bind it to `references/`, the current directory" in bootstrap
    assert "Read or equivalent local file capability" in bootstrap
    assert "read that replacement root in full, rebind `SKILL_DIR`" in bootstrap
    assert "Paths resolve relative to `SKILL_DIR`" in core
    metadata = yaml.safe_load(core.split("---", 2)[1])
    assert "Read" in metadata["allowed-tools"].split(", ")
    assert "references/*" in metadata["metadata"]["openclaw"]["files"]


def test_json_requests_load_the_structured_contract_without_agent_flag():
    routes = routing_table()
    assert routes["--agent mode or explicit machine-readable JSON"] == ("agent-mode",)
    output = root_text().split("## Output contract", 1)[1].split("**BADGE", 1)[0]
    assert "Explicit machine-readable JSON uses `--emit=json`" in output
    assert "verbatim engine stdout" in output
    assert "no prose badge, synthesis, footer, or invitation added" in output
    contract = reference_text("agent-mode")
    assert "--emit=json" in contract
    assert "--json-profile=raw" in contract


@pytest.fixture(scope="module")
def packaged_skill(tmp_path_factory):
    checkout = tmp_path_factory.mktemp("skill package source")
    skill = checkout / "skills" / "last30days"
    shutil.copytree(SKILL_ROOT, skill, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / ".gitattributes", checkout / ".gitattributes")
    copy_builder(checkout)
    git_home = checkout / "git-home"
    git_home.mkdir()
    env = {
        **os.environ,
        "HOME": str(git_home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    for command in (
        ["git", "-c", "init.templateDir=", "init", "-q"],
        ["git", "add", "--", ".gitattributes", "skills/last30days", str(BUILDER)],
        ["git", "-c", "user.name=Package test", "-c", "user.email=package@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "Package current skill files"],
        BUILD_COMMAND,
    ):
        result = subprocess.run(command, cwd=checkout, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stdout + result.stderr
    with zipfile.ZipFile(checkout / "dist" / "last30days.skill") as archive:
        archive.extractall(checkout / "installed skills")
    return checkout, checkout / "installed skills" / "last30days", env


def test_skill_archive_keeps_runtime_without_development_assets(packaged_skill):
    checkout, _, _ = packaged_skill
    with zipfile.ZipFile(checkout / "dist" / "last30days.skill") as archive:
        files = {entry.filename for entry in archive.infolist() if not entry.is_dir()}
        assert {path.split("/", 1)[0] for path in files} == {"last30days"}
        assert sum(path.endswith("/SKILL.md") for path in files) == 1
        assert len(files) <= 200
        assert "last30days/scripts/lib/vendor/bird-search/bird-search.mjs" in files
        assert "last30days/scripts/watchlist.py" in files
        assert "last30days/scripts/setup-keychain.sh" in files
        assert "last30days/scripts/setup-pass.sh" in files
        assert not any(path.startswith(("last30days/assets/", "last30days/agents/")) for path in files)
        assert files.isdisjoint(
            f"last30days/scripts/{name}"
            for name in (
                "build-skill.sh", "compare.sh", "evaluate_search_quality.py",
                "reddit_canary.py", "verify_v3.py", "x_lane_parity.py",
                "test_device_auth.py", "test-v1-vs-v2.sh",
            )
        )
        # No packaged file may be hidden by .skillignore (issue #1863).
        ignore_text = (SKILL_ROOT / ".skillignore").read_text(encoding="utf-8")
        ignore_entries = [
            line.strip()
            for line in ignore_text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        rel_files = {path.removeprefix("last30days/") for path in files}
        hidden = []
        from fnmatch import fnmatch
        for rel in sorted(rel_files):
            basename = rel.rsplit("/", 1)[-1]
            for pat in ignore_entries:
                if pat.endswith("/"):
                    if rel.startswith(pat) or f"/{pat}" in f"/{rel}":
                        hidden.append((rel, pat))
                elif "/" in pat:
                    if fnmatch(rel, pat):
                        hidden.append((rel, pat))
                elif fnmatch(rel, pat) or fnmatch(basename, pat):
                    hidden.append((rel, pat))
        assert not hidden, f"Packaged files excluded by .skillignore: {hidden}"


@pytest.fixture
def minimal_package_source(tmp_path):
    skill = tmp_path / "skills" / "last30days"
    scripts = skill / "scripts"
    library = scripts / "lib"
    library.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Test skill\n", encoding="utf-8")
    shutil.copy2(SKILL_ROOT / "scripts" / "build-skill.sh", scripts)
    copy_builder(tmp_path)
    git = shutil.which("git")
    assert git is not None

    def run(*command, check=True):
        return subprocess.run(
            command, cwd=tmp_path, text=True, capture_output=True, check=check, timeout=30,
            env={
                "PATH": os.pathsep.join((str(Path(sys.executable).parent), str(Path(git).parent), os.defpath)),
                "HOME": str(tmp_path),
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )

    def commit_and_build():
        run("git", "add", "--", "skills/last30days", str(BUILDER))
        run(
            "git", "-c", "user.name=Package test", "-c", "user.email=package@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Package skill files",
        )
        return run(*BUILD_COMMAND, check=False)

    run("git", "-c", "init.templateDir=", "init", "-q")
    return library, commit_and_build


def test_skill_archive_accepts_200_files_and_preserves_last_build_when_over_limit(
    tmp_path, minimal_package_source,
):
    library, commit_and_build = minimal_package_source
    for index in range(198):
        (library / f"module_{index}.py").touch()
    (library / "additional_runtime.py").write_bytes(b"PACKAGED = True\n")

    result = commit_and_build()
    assert result.returncode == 0, result.stdout + result.stderr
    artifact = tmp_path / "dist" / "last30days.skill"
    with zipfile.ZipFile(artifact) as archive:
        assert sum(not entry.is_dir() for entry in archive.infolist()) == 200
        assert archive.read("last30days/scripts/lib/additional_runtime.py") == b"PACKAGED = True\n"

    (library / "additional_runtime.py").write_bytes(b"PACKAGED = 2\n")
    result = commit_and_build()
    assert result.returncode == 0, result.stdout + result.stderr
    with zipfile.ZipFile(artifact) as archive:
        assert archive.read("last30days/scripts/lib/additional_runtime.py") == b"PACKAGED = 2\n"
    built = artifact.read_bytes()

    (library / "over_capacity.py").touch()
    result = commit_and_build()
    assert result.returncode == 1
    assert "201 files in zip" in result.stderr
    assert artifact.read_bytes() == built


@pytest.mark.parametrize("staged", [False, True], ids=["worktree", "index"])
def test_skill_archive_refuses_dirty_inputs(tmp_path, minimal_package_source, staged):
    _, commit_and_build = minimal_package_source
    assert commit_and_build().returncode == 0
    artifact = tmp_path / "dist" / "last30days.skill"
    built = artifact.read_bytes()
    manifest = tmp_path / "skills" / "last30days" / "SKILL.md"
    manifest.write_text("# Changed\n", encoding="utf-8")
    if staged:
        subprocess.run(["git", "add", "--", str(manifest)], cwd=tmp_path, check=True)
    result = subprocess.run(BUILD_COMMAND, cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 1 and "working tree is dirty" in result.stderr
    assert artifact.read_bytes() == built


@pytest.mark.parametrize("autocrlf", ["true", "false"])
def test_skill_archive_preserves_committed_bytes_across_git_checkout_settings(
    tmp_path, minimal_package_source, autocrlf,
):
    library, commit_and_build = minimal_package_source
    subprocess.run(["git", "config", "core.autocrlf", autocrlf], cwd=tmp_path, check=True)
    (library / "module.py").write_bytes(b"first = 1\nsecond = 2\n")
    (library / "data.bin").write_bytes(b"\0\r\n\xff\n")
    result = commit_and_build()
    assert result.returncode == 0, result.stderr
    with zipfile.ZipFile(tmp_path / "dist" / "last30days.skill") as archive:
        for name in ("module.py", "data.bin"):
            member = f"last30days/scripts/lib/{name}"
            committed = subprocess.check_output(["git", "show", f"HEAD:skills/{member}"], cwd=tmp_path)
            assert archive.read(member) == committed


@pytest.mark.parametrize("extra_manifest", [False, True], ids=["missing", "duplicate"])
def test_skill_archive_requires_one_root_manifest(tmp_path, minimal_package_source, extra_manifest):
    library, commit_and_build = minimal_package_source
    assert commit_and_build().returncode == 0
    artifact = tmp_path / "dist" / "last30days.skill"
    built = artifact.read_bytes()
    if extra_manifest:
        (library / "SKILL.md").write_text("# Duplicate\n", encoding="utf-8")
    else:
        (library.parents[1] / "SKILL.md").unlink()
    result = commit_and_build()
    assert result.returncode == 1 and "expected exactly one SKILL.md" in result.stderr
    assert artifact.read_bytes() == built
    assert list(artifact.parent.iterdir()) == [artifact]


@pytest.mark.parametrize("use_symlink", [False, True], ids=["directory", "symlink"])
def test_skill_archive_rejects_directory_output(tmp_path, minimal_package_source, use_symlink):
    _, commit_and_build = minimal_package_source
    artifact = tmp_path / "dist" / "last30days.skill"
    target = tmp_path / "output directory" if use_symlink else artifact
    artifact.parent.mkdir()
    target.mkdir()
    if use_symlink:
        try:
            artifact.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # Windows can create a directory junction without symlink privileges.
            import _winapi
            _winapi.CreateJunction(str(target), str(artifact))

    result = commit_and_build()

    assert result.returncode == 1, result.stdout + result.stderr
    assert "error: cannot replace dist/last30days.skill: destination is a directory" in result.stderr
    assert artifact.is_dir()
    assert (artifact.is_symlink() or artifact.is_junction()) == use_symlink
    assert list(target.iterdir()) == []
    assert list(artifact.parent.iterdir()) == [artifact]


def test_skill_archive_contains_the_actual_routed_reference_bytes(packaged_skill):
    checkout, installed, env = packaged_skill
    assert (installed / "SKILL.md").read_bytes() == (SKILL_ROOT / "SKILL.md").read_bytes()
    for names in ROUTES.values():
        for name in names:
            assert reference_text(name, installed) == reference_text(name)
    result = subprocess.run(
        ["git", "archive", "--format=zip", "HEAD"], cwd=checkout, env=env,
        capture_output=True, check=True,
    )
    with zipfile.ZipFile(io.BytesIO(result.stdout)) as repository_archive:
        for name in {name for names in ROUTES.values() for name in names}:
            path = f"skills/last30days/references/{name}.md"
            assert path in repository_archive.namelist(), f"plugin archive omits {path}"
            assert repository_archive.read(path) == (SKILL_ROOT / "references" / f"{name}.md").read_bytes()


def test_packaged_runtime_resolves_from_a_path_with_spaces_outside_cwd(packaged_skill, tmp_path):
    _, installed, _ = packaged_skill
    assert " " in str(installed)
    runtime = reference_text("runtime", installed)
    assignment = re.findall(r"^LAST30DAYS_MEMORY_DIR=.*$", runtime, re.M)
    assert len(assignment) == 1
    env = {
        "PATH": os.defpath,
        "HOME": str(tmp_path / "home"),
        "SKILL_DIR": str(installed),
        "LAST30DAYS_PYTHON": sys.executable,
        "LAST30DAYS_CONFIG_DIR": str(tmp_path / "config"),
        "LAST30DAYS_CACHE_DIR": str(tmp_path / "cache"),
        "LAST30DAYS_MEMORY_DIR": str(tmp_path / "saved research"),
    }
    if os.name == "nt":
        # Windows Python needs SystemRoot to initialize TLS in the packaged CLI.
        env.update(SystemRoot=os.environ["SystemRoot"], TEMP=str(tmp_path), TMP=str(tmp_path))
        command = [sys.executable, str(installed / "scripts" / "last30days.py"), "--resolve-save-dir"]
    else:
        script = tmp_path / "resolve.sh"
        script.write_text(assignment[0] + '\nprintf "%s" "$LAST30DAYS_MEMORY_DIR"\n', encoding="utf-8")
        command = [shutil.which("bash"), "--noprofile", "--norc", "-e", str(script)]
    result = subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.rstrip("\r\n") == str(tmp_path / "saved research")
    assert not list(installed.rglob("__pycache__"))
    assert not list(installed.rglob("*.pyc"))
