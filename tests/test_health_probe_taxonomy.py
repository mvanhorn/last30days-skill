"""Tests for the uniform dependency-probe taxonomy in scripts/lib/health.py.

Covers the doctor-command probe layer (issue #692 class): every probed external
dependency (yt-dlp, Printing Press CLIs, node, ffmpeg) must report
ok | missing | broken | timeout with a package-manager-aware prescription.
The stale-shim false negative — shutil.which resolves a binary that cannot
exec — must classify as ``broken`` with a *reinstall* prescription, never as
available.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from lib import health


@pytest.fixture(autouse=True)
def _fresh_probe_cache():
    """Probes memoize per process; isolate every test."""
    health.clear_dependency_probe_cache()
    yield
    health.clear_dependency_probe_cache()


def _which_map(mapping):
    """shutil.which side_effect resolving only the names in ``mapping``."""
    def _which(name, *args, **kwargs):
        return mapping.get(name)
    return _which


def _completed(rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["x"], returncode=rc, stdout=stdout, stderr=stderr)


class TestMissing:
    """Scenario 1: binary absent from PATH -> missing + installer prescription."""

    def test_ytdlp_missing_brew_prescription(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"brew": "/opt/homebrew/bin/brew"})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status == health.MISSING
        assert probe.off_path is False  # genuinely absent, not merely off-PATH
        assert probe.prescription == "brew install yt-dlp"
        assert probe.owner_pkg_manager == "brew"
        assert "not found on PATH" in probe.detail

    def test_ytdlp_missing_pipx_prescription_when_no_brew(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"pipx": "/usr/local/bin/pipx"})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status == health.MISSING
        assert probe.prescription == "pipx install yt-dlp"
        assert probe.owner_pkg_manager == "pipx"

    def test_pp_cli_missing_prescribes_printing_press_install(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("digg-pp-cli")
        assert probe.status == health.MISSING
        assert "printing-press-library" in probe.prescription
        assert "install digg --cli-only" in probe.prescription
        assert probe.owner_pkg_manager == "npx"

    def test_node_missing_nvm_prescription_when_no_brew(self, monkeypatch, tmp_path):
        monkeypatch.setenv("NVM_DIR", str(tmp_path))
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("node")
        assert probe.status == health.MISSING
        assert "nvm install" in probe.prescription
        assert probe.owner_pkg_manager == "nvm"

    def test_ffmpeg_missing_apt_prescription_when_no_brew(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"apt-get": "/usr/bin/apt-get"})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("ffmpeg")
        assert probe.status == health.MISSING
        assert "apt-get install" in probe.prescription
        assert probe.owner_pkg_manager == "apt"

    def test_missing_with_no_manager_still_prescribes_something(self, monkeypatch):
        monkeypatch.delenv("NVM_DIR", raising=False)
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({})), \
             mock.patch.object(health, "_nvm_present", return_value=False), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status == health.MISSING
        assert probe.prescription  # never an empty prescription for missing
        assert probe.owner_pkg_manager == ""


class TestBroken:
    """Scenario 2: which resolves but exec fails -> broken + REINSTALL prescription."""

    def test_stale_shim_exec_oserror_is_broken_not_ok(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"yt-dlp": "/x/yt-dlp", "brew": "/x/brew"})), \
             mock.patch.object(health.subproc, "run_with_timeout", side_effect=OSError("exec format error")):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status == health.BROKEN
        assert probe.prescription == "brew reinstall yt-dlp"
        assert "reinstall" in probe.prescription.lower()

    def test_nonzero_version_exit_is_broken(self):
        fake = _completed(rc=1, stderr="ModuleNotFoundError: No module named 'yt_dlp'")
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"yt-dlp": "/x/yt-dlp", "brew": "/x/brew"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=fake):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status == health.BROKEN
        assert "ModuleNotFoundError" in probe.detail
        assert "reinstall" in probe.prescription.lower()

    def test_broken_pp_cli_prescribes_rerunning_install(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"digg-pp-cli": "/x/digg-pp-cli"})), \
             mock.patch.object(health.subproc, "run_with_timeout", side_effect=OSError("bad exec")):
            probe = health.probe_dependency("digg-pp-cli")
        assert probe.status == health.BROKEN
        assert "printing-press-library" in probe.prescription
        assert "install digg --cli-only" in probe.prescription

    def test_real_stale_shim_on_disk(self, tmp_path, monkeypatch):
        """A launcher is discoverable on PATH but cannot execute (#692)."""
        shim = tmp_path / ("fake-pp-cli.exe" if os.name == "nt" else "fake-pp-cli")
        shim.write_text("#!/nonexistent-interpreter/python3\nprint('hi')\n")
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        monkeypatch.setenv("PATH", str(tmp_path))
        probe = health.probe_dependency("fake-pp-cli")
        assert probe.status == health.BROKEN
        fix = probe.prescription.lower()
        assert "reinstall" in fix or "re-run" in fix


class TestTimeout:
    """Scenario 3: slow probe -> timeout, distinct message, bounded budget."""

    def test_timeout_status_and_message(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"ffmpeg": "/x/ffmpeg", "brew": "/x/brew"})), \
             mock.patch.object(
                 health.subproc, "run_with_timeout",
                 side_effect=health.subproc.SubprocTimeout("ffmpeg timed out"),
             ):
            probe = health.probe_dependency("ffmpeg")
        assert probe.status == health.TIMEOUT
        assert "timed out" in probe.detail

    def test_probe_budget_is_bounded(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"node": "/x/node", "brew": "/x/brew"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout="v22.1.0")) as run:
            health.probe_dependency("node")
        assert run.call_args.kwargs["timeout"] <= health.PROBE_TIMEOUT


class TestOk:
    """Scenario 4: healthy binary -> ok, no prescription."""

    def test_healthy_binary_ok_no_prescription(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"yt-dlp": "/x/yt-dlp", "brew": "/x/brew"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout="2026.06.09\n")):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status == health.OK
        assert probe.ok
        assert probe.prescription == ""
        assert "2026.06.09" in probe.detail

    def test_real_healthy_binary_end_to_end(self, monkeypatch):
        """Integration: a real executable on a real PATH, no mocks."""
        binary = Path(sys.executable)
        monkeypatch.setenv("PATH", str(binary.parent))
        probe = health.probe_dependency(binary.name)
        assert probe.status == health.OK
        assert f"Python {sys.version_info.major}.{sys.version_info.minor}." in probe.detail
        assert probe.prescription == ""


class TestOffPath:
    """Scenario 5: on disk but off PATH -> missing + PATH-fix, never ok."""

    def test_off_path_binary_is_missing_with_path_fix(self, tmp_path):
        binary = tmp_path / "digg-pp-cli"
        binary.write_text("#!/bin/sh\necho ok\n")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"npx": "/x/npx"})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[tmp_path]):
            probe = health.probe_dependency("digg-pp-cli")
        assert probe.status == health.MISSING
        assert probe.off_path is True
        assert "PATH" in probe.prescription
        assert str(tmp_path) in probe.prescription or "$HOME" in probe.prescription
        assert str(binary) in probe.detail or "$HOME" in probe.detail

    def test_off_path_never_reports_ok(self, tmp_path):
        binary = tmp_path / "yt-dlp"
        binary.write_text("#!/bin/sh\necho 2026.06.09\n")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"brew": "/x/brew"})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[tmp_path]):
            probe = health.probe_dependency("yt-dlp")
        assert probe.status != health.OK
        assert not probe.ok


class TestCachingAndRegistry:
    """Probes are memoized per process; the registry covers all doctor deps."""

    def test_probe_memoized_single_subprocess(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"node": "/x/node", "brew": "/x/brew"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout="v22.1.0")) as run:
            first = health.probe_dependency("node")
            second = health.probe_dependency("node")
        assert run.call_count == 1
        assert first is second

    def test_clear_cache_reprobes(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"node": "/x/node", "brew": "/x/brew"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout="v22.1.0")) as run:
            health.probe_dependency("node")
            health.clear_dependency_probe_cache()
            health.probe_dependency("node")
        assert run.call_count == 2

    def test_probe_dependencies_covers_known_set(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probes = health.probe_dependencies()
        assert set(probes) == set(health.KNOWN_DEPENDENCIES)
        assert {"yt-dlp", "digg-pp-cli", "yahoo-finance-pp-cli", "node", "ffmpeg"} <= set(probes)
        for probe in probes.values():
            assert probe.status == health.MISSING
            assert probe.prescription

    def test_any_pp_cli_name_gets_printing_press_prescription(self):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("espn-pp-cli")
        assert probe.status == health.MISSING
        assert "install espn --cli-only" in probe.prescription
        assert probe.owner_pkg_manager == "npx"


    def test_yahoo_finance_cli_prescribes_the_pinned_catalog_install(self):
        from lib import setup_wizard

        with mock.patch.object(health.shutil, "which", side_effect=_which_map({})), \
             mock.patch.object(health, "_off_path_candidate_dirs", return_value=[]):
            probe = health.probe_dependency("yahoo-finance-pp-cli")
        assert probe.status == health.MISSING
        assert probe.off_path is False
        assert probe.prescription == (
            f"npx -y {setup_wizard.PRINTING_PRESS_NPM} install yahoo-finance --cli-only"
        )
        assert probe.owner_pkg_manager == "npx"


class TestWindowsPrintingPressCandidates:
    """F15 regression (docs/solutions/integration-issues/
    digg-cli-agent-path-setup-wizard.md): the Windows managed install dir
    (%LOCALAPPDATA%/Programs/PrintingPress/bin) must be in the shared
    candidate-dir source so an installed-but-off-PATH digg-pp-cli gets a
    PATH fix, never "never installed".

    os.name is patched only in health's namespace (a delegating stub) —
    patching the global os.name would flip pathlib to WindowsPath and break
    Path construction on posix.
    """

    class _NtOs:
        """Delegates to the real os module but reports name == 'nt'."""
        name = "nt"

        def __getattr__(self, attr):
            return getattr(os, attr)

    def _nt(self):
        return mock.patch.object(health, "os", self._NtOs())

    def test_windows_dir_in_candidates_when_localappdata_set(self, tmp_path):
        with self._nt(), \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path)}):
            dirs = health._off_path_candidate_dirs()
        assert tmp_path / "Programs" / "PrintingPress" / "bin" in dirs

    def test_windows_dir_absent_without_localappdata(self):
        env_clean = {k: v for k, v in os.environ.items()
                     if k.lower() != "localappdata"}
        with self._nt(), \
             mock.patch.dict(os.environ, env_clean, clear=True):
            assert health.windows_printing_press_bin_dir() is None

    def test_posix_has_no_windows_dir(self, tmp_path):
        with mock.patch.object(health, "os") as host:
            host.name = "posix"
            host.environ = {"LOCALAPPDATA": str(tmp_path)}
            assert health.windows_printing_press_bin_dir() is None

    def test_windows_off_path_digg_reports_path_fix(self, tmp_path):
        # Binary present ONLY in the PrintingPress dir: missing + off_path +
        # PATH prescription — the documented failure mode said "never installed".
        pp_dir = tmp_path / "Programs" / "PrintingPress" / "bin"
        pp_dir.mkdir(parents=True)
        binary = pp_dir / "digg-pp-cli.exe"
        binary.write_text("#!/bin/sh\necho ok\n")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        fake_home = tmp_path / "home"
        with self._nt(), \
             mock.patch.dict(os.environ,
                             {"LOCALAPPDATA": str(tmp_path),
                              "GOPATH": str(tmp_path / "gopath")}), \
             mock.patch.object(health.Path, "home", return_value=fake_home), \
             mock.patch.object(health.shutil, "which",
                               side_effect=_which_map({"npx": "/x/npx"})):
            probe = health.probe_dependency("digg-pp-cli")
        assert probe.status == health.MISSING
        assert probe.off_path is True
        assert "PATH" in probe.prescription
        assert str(pp_dir) in probe.prescription or str(pp_dir) in probe.detail

    @pytest.mark.parametrize("layout", ["local", "go", "gopath", "managed"])
    def test_setup_recognizes_windows_pp_binaries_before_installing(self, tmp_path, monkeypatch, layout):
        from lib import setup_wizard

        home = tmp_path / "home"
        gopath = tmp_path / "custom go"
        appdata = tmp_path / "LocalAppData"
        directory = {
            "local": home / ".local" / "bin",
            "go": home / "go" / "bin",
            "gopath": gopath / "bin",
            "managed": appdata / "Programs" / "PrintingPress" / "bin",
        }[layout]
        directory.mkdir(parents=True)
        for name in [setup_wizard.DIGG_CLI_BIN, *(item[2] for item in setup_wizard.PP_DEFAULT_SOURCES)]:
            binary = directory / f"{name}.exe"
            binary.touch()
            binary.chmod(0o755)
        monkeypatch.setenv("GOPATH", str(gopath))
        monkeypatch.setenv("LOCALAPPDATA", str(appdata))
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setattr(setup_wizard.shutil, "which", lambda name: None)
        with self._nt(), mock.patch.object(setup_wizard, "_run_npx_install") as install:
            installed, action, _, path = setup_wizard._install_digg_cli()
            sources = setup_wizard.install_default_pp_sources()
        assert not installed and action == "installed_off_path"
        assert Path(path) == directory / "digg-pp-cli.exe"
        for source, _, name in setup_wizard.PP_DEFAULT_SOURCES:
            assert sources[source] == {
                "installed": False, "action": "installed_off_path", "path": str(directory / f"{name}.exe"),
            }
        install.assert_not_called()


class TestHelperMinimumVersion:
    """A default helper below the engine's minimum reads as outdated, with the
    upgrade command; a helper with no minimum or an unreadable version never
    does."""

    def _probe(self, name, version_line):
        with mock.patch.object(health.shutil, "which", side_effect=_which_map({name: f"/x/{name}"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout=version_line)):
            return health.probe_dependency(name)

    def test_versions_parse_as_dotted_integer_tuples(self):
        assert health.parse_version("digg-pp-cli 2026.11.1") == (2026, 11, 1)
        assert health.parse_version("yahoo-finance-pp-cli 1.0.0") == (1, 0, 0)
        assert health.parse_version("digg-pp-cli v2026.10.2\n") == (2026, 10, 2)
        assert health.parse_version("digg-pp-cli dev") is None
        assert health.parse_version("") is None

    def test_digg_and_techmeme_have_minimums(self):
        assert set(health.MIN_HELPER_VERSIONS) == {"digg-pp-cli", "techmeme-pp-cli"}
        # 2026.11.1 is the first techmeme-pp-cli whose search takes --pages.
        assert health.MIN_HELPER_VERSIONS["techmeme-pp-cli"] == (2026, 11, 1)

    def test_techmeme_before_the_dates_fix_is_outdated(self):
        probe = self._probe("techmeme-pp-cli", "techmeme-pp-cli 2026.6.2\n")
        assert probe.ok
        assert probe.outdated is True
        assert probe.prescription == health.helper_upgrade_cmd("techmeme")
        assert "older than 2026.11.1" in probe.detail

    def test_techmeme_with_dates_but_no_pages_is_outdated(self):
        probe = self._probe("techmeme-pp-cli", "techmeme-pp-cli 2026.9.1\n")
        assert probe.ok
        assert probe.outdated is True
        assert "older than 2026.11.1" in probe.detail
        # It still works on one page, so doctor must not call it uncallable.
        assert "the oldest the engine can call" not in probe.detail
        assert "first 10 results" in probe.detail

    def test_techmeme_at_the_pages_release_is_current(self):
        probe = self._probe("techmeme-pp-cli", "techmeme-pp-cli 2026.11.1\n")
        assert probe.outdated is False
        assert probe.prescription == ""
        assert probe.detail == "techmeme-pp-cli 2026.11.1"

    def test_digg_below_minimum_is_outdated_with_the_upgrade_command(self):
        probe = self._probe("digg-pp-cli", "digg-pp-cli 2026.7.1\n")
        assert probe.ok  # it still runs; outdated is not broken
        assert probe.outdated is True
        assert probe.prescription == health.helper_upgrade_cmd("digg")
        assert "2026.7.1" in probe.detail
        assert "older than" in probe.detail

    def test_digg_at_minimum_is_current(self):
        minimum = ".".join(str(n) for n in health.MIN_HELPER_VERSIONS["digg-pp-cli"])
        probe = self._probe("digg-pp-cli", f"digg-pp-cli {minimum}\n")
        assert probe.outdated is False
        assert probe.prescription == ""
        assert probe.detail == f"digg-pp-cli {minimum}"

    def test_unparseable_digg_version_is_unknown_not_outdated(self):
        probe = self._probe("digg-pp-cli", "digg-pp-cli dev\n")
        assert probe.ok
        assert probe.outdated is None
        assert probe.prescription == ""
        assert "version unknown" in probe.detail
        assert "older than" not in probe.detail

    def test_helper_with_no_minimum_is_never_outdated(self):
        probe = self._probe("yahoo-finance-pp-cli", "yahoo-finance-pp-cli 1.0.0\n")
        assert probe.ok
        assert probe.outdated is None
        assert probe.prescription == ""
        assert probe.detail == "yahoo-finance-pp-cli 1.0.0"

    def test_upgrade_command_is_the_pinned_catalog_install(self):
        assert health.PRINTING_PRESS_NPM == "@mvanhorn/printing-press-library@0.1.27"
        assert health.helper_upgrade_cmd("digg") == (
            f"npx -y {health.PRINTING_PRESS_NPM} install digg --cli-only"
        )

    def test_outdated_check_runs_no_version_exec_without_a_minimum(self):
        with mock.patch.object(health.subproc, "run_with_timeout") as run:
            assert health.helper_outdated("yahoo-finance-pp-cli", "/x/yahoo-finance-pp-cli") is None
        run.assert_not_called()

    def test_outdated_check_execs_the_resolved_path(self):
        with mock.patch.object(
            health.subproc, "run_with_timeout", return_value=_completed(stdout="digg-pp-cli 2026.7.1"),
        ) as run:
            assert health.helper_outdated("digg-pp-cli", "/x/digg-pp-cli") is True
        assert run.call_args.args[0] == ["/x/digg-pp-cli", "--version"]

    def test_outdated_check_is_unknown_when_the_version_exec_fails(self):
        with mock.patch.object(health.subproc, "run_with_timeout", side_effect=OSError("bad exec")):
            assert health.helper_outdated("digg-pp-cli", "/x/digg-pp-cli") is None

    def test_doctor_reports_an_outdated_digg_with_the_upgrade_command(self):
        from lib import doctor

        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"digg-pp-cli": "/x/digg-pp-cli"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout="digg-pp-cli 2026.7.1")), \
             mock.patch("lib.digg.cli_searches_all_topics", return_value=None):
            record = doctor._digg_record({})
        # Its searches fail, so it is not ok, but it is present, not missing.
        assert record["status"] == health.DEGRADED
        assert health.helper_upgrade_cmd("digg") in record["fix"]
        assert "older than" in record["detail"]

    def test_doctor_reports_an_unreadable_digg_version_as_unknown(self):
        from lib import doctor

        with mock.patch.object(health.shutil, "which", side_effect=_which_map({"digg-pp-cli": "/x/digg-pp-cli"})), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=_completed(stdout="digg-pp-cli dev")), \
             mock.patch("lib.digg.cli_searches_all_topics", return_value=True):
            record = doctor._digg_record({})
        assert record["status"] == health.OK
        assert record["fix"] == ""
        assert "version unknown" in record["detail"]
        assert "older than" not in record["detail"]


class TestRunOutcomeTaxonomy:
    """The per-run outcome vocabulary must stay enumerated in lockstep across
    ``health`` (constants), ``schema.RunOutcomeState`` (the export Literal),
    ``SourceOutcome`` validation, and the pipeline's failure-specificity
    ladder. ``payment-required`` (credit exhaustion, HTTP 402) is its own
    state, distinct from ``auth-failed``: "top up credits" is a different
    user action from "re-authenticate".
    """

    def test_payment_required_constant_and_alias(self):
        from lib import schema

        assert health.PAYMENT_REQUIRED == "payment-required"
        assert schema.PAYMENT_REQUIRED == health.PAYMENT_REQUIRED

    def test_literal_and_validation_enumerate_every_run_state(self):
        import typing

        from lib import schema

        literal_states = set(typing.get_args(schema.RunOutcomeState))
        assert "payment-required" in literal_states
        # Every Literal member constructs; the Literal is the export contract.
        for state in literal_states:
            schema.SourceOutcome(source="x", state=state)
        with pytest.raises(ValueError):
            schema.SourceOutcome(source="x", state="not-a-state")

    def test_payment_required_is_a_failure_state_next_to_auth_failed(self):
        from lib import pipeline

        ladder = pipeline._FAILURE_SPECIFICITY
        assert health.PAYMENT_REQUIRED in ladder
        assert ladder[health.AUTH_FAILED] < ladder[health.PAYMENT_REQUIRED] < ladder[health.RATE_LIMITED]

    def test_credits_exhausted_label_is_source_aware(self):
        assert health.credits_exhausted_label("x") == "X API credits exhausted"
        assert health.credits_exhausted_label("reddit") == "credits exhausted"
