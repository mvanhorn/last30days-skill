"""Windows Printing Press CLIs off PATH (#1434).

- The engine appends %LOCALAPPDATA%/Programs/PrintingPress/bin to its own
  PATH so Digg/arXiv/Techmeme/Yahoo Finance activate without a manual edit.
- Off-PATH prescriptions use a Windows-correct command, not bash ``export``.
- The setup summary names the "Go is required" cause instead of only telling
  the user to re-run the command that just failed.
"""

from __future__ import annotations

import os
from unittest import mock

import pytest

from lib import health, setup_wizard


class _NtOs:
    """Delegates to the real os module but reports name == 'nt'.

    Patched only in health's namespace so pathlib keeps the host's Path flavour.
    """

    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


class _PosixOs(_NtOs):
    name = "posix"


def _nt():
    return mock.patch.object(health, "os", _NtOs())


def _posix():
    return mock.patch.object(health, "os", _PosixOs())


def _pp_dir(tmp_path):
    return tmp_path / "Programs" / "PrintingPress" / "bin"


class TestAddManagedBinDirToPath:
    def test_appends_existing_windows_dir(self, tmp_path):
        pp_dir = _pp_dir(tmp_path)
        pp_dir.mkdir(parents=True)
        with _nt(), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path), "PATH": "C:\\first"}):
            added = health.add_managed_bin_dir_to_path()
            path = os.environ["PATH"]
        assert added == pp_dir
        # Appended, so anything the user already put on PATH keeps precedence.
        assert path == f"C:\\first{os.pathsep}{pp_dir}"

    def test_idempotent(self, tmp_path):
        _pp_dir(tmp_path).mkdir(parents=True)
        with _nt(), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path), "PATH": "C:\\first"}):
            health.add_managed_bin_dir_to_path()
            assert health.add_managed_bin_dir_to_path() is None
            assert os.environ["PATH"].count(str(_pp_dir(tmp_path))) == 1

    def test_noop_when_dir_missing(self, tmp_path):
        with _nt(), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path), "PATH": "C:\\first"}):
            assert health.add_managed_bin_dir_to_path() is None
            assert os.environ["PATH"] == "C:\\first"

    def test_noop_on_posix(self, tmp_path):
        _pp_dir(tmp_path).mkdir(parents=True)
        with _posix(), \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path), "PATH": "/usr/bin"}):
            assert health.add_managed_bin_dir_to_path() is None
            assert os.environ["PATH"] == "/usr/bin"


class TestPathEditPrescription:
    def test_windows_uses_powershell_not_export(self):
        with _nt():
            text = health.path_edit_prescription(r"C:\Users\u\go\bin", "digg-pp-cli")
        assert "export PATH" not in text
        assert "SetEnvironmentVariable('Path'" in text
        assert r";C:\Users\u\go\bin', 'User')" in text
        assert "restart your agent host" in text

    def test_posix_keeps_export(self):
        with _posix():
            text = health.path_edit_prescription("$HOME/.local/bin", "digg-pp-cli")
        assert text == (
            'add $HOME/.local/bin to PATH (e.g. export PATH="$HOME/.local/bin:$PATH") '
            "so digg-pp-cli resolves"
        )


_GO_STDERR = (
    "npm warn something\n"
    "Go is required to install Printing Press CLIs. Install Go with: winget install GoLang.Go\n"
)


class TestSetupSummaryNamesGo:
    def test_digg_install_failed_names_go(self):
        text = setup_wizard.get_setup_status_text(
            {"digg_action": "install_failed", "digg_stderr": _GO_STDERR}
        )
        assert "Digg CLI install failed: Go is required" in text
        assert "winget install GoLang.Go" in text
        assert setup_wizard.DIGG_INSTALL_CMD in text

    def test_pp_source_install_failed_names_go(self):
        text = setup_wizard.get_setup_status_text(
            {"pp_sources": {"arxiv": {"installed": False, "action": "install_failed", "stderr": _GO_STDERR}}}
        )
        assert "arXiv CLI install failed: Go is required" in text

    def test_other_failure_keeps_manual_rerun_line(self):
        text = setup_wizard.get_setup_status_text(
            {"digg_action": "install_failed", "digg_stderr": "network unreachable"}
        )
        assert f"Digg CLI install failed — run `{setup_wizard.DIGG_INSTALL_CMD}` manually" in text


def test_windows_path_command_escapes_apostrophes():
    """A user folder like O'Brien must not close the PowerShell string early."""
    with _nt():
        text = health.path_edit_example(r"C:\Users\O'Brien\go\bin")
    assert r"';C:\Users\O''Brien\go\bin'" in text


def test_successful_install_puts_the_managed_dir_on_path(tmp_path, monkeypatch):
    """Fresh Windows setup: the managed dir only exists after the install, so
    the install itself must put it on PATH before callers check shutil.which,
    or setup tells the user to edit PATH for no reason."""
    monkeypatch.setattr(setup_wizard.shutil, "which", lambda name: "npx")
    monkeypatch.setattr(
        setup_wizard.subprocess, "run",
        lambda *a, **k: mock.Mock(returncode=0, stderr=""),
    )
    with mock.patch.object(setup_wizard.health, "add_managed_bin_dir_to_path") as add:
        action, _ = setup_wizard._run_npx_install("digg")
    assert action == ""
    add.assert_called_once()


def test_grok_off_path_finding_tells_windows_users_to_restart(tmp_path):
    from lib import backends

    off = tmp_path / "grok.exe"
    with _nt(), mock.patch.object(backends, "which", return_value=None), \
         mock.patch.object(health, "_off_path_binary", return_value=off):
        finding = backends._probe_grok({})
    assert "restart your agent host" in finding.prescription


@pytest.mark.parametrize("use_custom_prefix", [False, True])
def test_doctor_and_setup_find_off_path_npm_launchers(tmp_path, monkeypatch, use_custom_prefix):
    from lib import backends

    appdata = tmp_path / "Roaming"
    default = appdata / "npm"
    default.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("NPM_CONFIG_PREFIX", raising=False)
    for name in ("grok", "brightdata"):
        (default / f"{name}.cmd").touch()
    prefix = default
    if use_custom_prefix:
        prefix = tmp_path / "custom prefix"
        prefix.mkdir()
        monkeypatch.setenv("NPM_CONFIG_PREFIX", str(prefix))
        for name in ("grok", "brightdata"):
            (prefix / f"{name}.cmd").touch()
    monkeypatch.setattr(health.shutil, "which", lambda name: None)
    monkeypatch.setattr(backends, "which", lambda name: None)
    monkeypatch.setattr(setup_wizard.brightdata, "has_credentials", lambda config: True)
    with _nt():
        grok = health._probe_dependency_uncached("grok", 1)
        backend = backends._probe_grok({})
        brightdata = setup_wizard.brightdata_status({})
    assert grok.off_path and grok.status == health.MISSING
    assert str(prefix / "grok.cmd") in grok.detail
    assert str(prefix / "grok.cmd") in backend.detail
    assert "restart your agent host" in backend.prescription
    assert brightdata["action"] == "installed_off_path"
    assert brightdata["path"] == str(prefix / "brightdata.cmd")
    assert not brightdata["engine_active"]


def test_windows_npm_discovery_ignores_non_launchers_and_relative_prefixes(tmp_path, monkeypatch):
    default = tmp_path / "npm"
    default.mkdir()
    (default / "grok").touch()
    (default / "grok.ps1").touch()
    relative = tmp_path / "relative"
    relative.mkdir()
    (relative / "grok.cmd").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("NPM_CONFIG_PREFIX", "relative")
    with _nt():
        assert health.windows_npm_launcher("grok") is None
    (default / "grok.cmd").touch()
    with _posix():
        assert health.windows_npm_launcher("grok") is None
