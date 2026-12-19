"""Tests for the first-run setup wizard module."""

import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from lib import setup_wizard
import last30days as cli


class _NtOs:
    """Delegates to the real os module but reports name == 'nt'.

    Patched only in setup_wizard's own namespace (mirrors
    tests/test_health_probe_taxonomy.py's ``_NtOs``) so pathlib and the rest
    of the test process are unaffected.
    """
    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


class _PosixOs:
    """Delegates to the real os module but reports name == 'posix'."""
    name = "posix"

    def __getattr__(self, attr):
        return getattr(os, attr)


class TestIsFirstRun:
    """Tests for is_first_run()."""

    def test_first_run_when_setup_complete_not_set(self):
        """SETUP_COMPLETE not in config -> first run."""
        config = {"AUTH_TOKEN": "abc", "CT0": "xyz"}
        assert setup_wizard.is_first_run(config) is True

    def test_first_run_when_setup_complete_is_none(self):
        """SETUP_COMPLETE=None -> first run."""
        config = {"SETUP_COMPLETE": None}
        assert setup_wizard.is_first_run(config) is True

    def test_first_run_when_setup_complete_is_empty(self):
        """SETUP_COMPLETE="" -> first run."""
        config = {"SETUP_COMPLETE": ""}
        assert setup_wizard.is_first_run(config) is True

    def test_not_first_run_when_setup_complete_true(self):
        """SETUP_COMPLETE=true -> not first run."""
        config = {"SETUP_COMPLETE": "true"}
        assert setup_wizard.is_first_run(config) is False

    def test_not_first_run_when_setup_complete_any_value(self):
        """SETUP_COMPLETE set to any truthy value -> not first run."""
        config = {"SETUP_COMPLETE": "yes"}
        assert setup_wizard.is_first_run(config) is False


class TestRunAutoSetup:
    """Tests for run_auto_setup()."""

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_cookies_found(self, mock_which, mock_extract):
        """When cookies are found, results dict includes them."""
        mock_extract.return_value = ({"auth_token": "abc", "ct0": "xyz"}, "chrome")
        mock_which.return_value = "/usr/local/bin/yt-dlp"

        config = {}
        results = setup_wizard.run_auto_setup(config, allow_browser_cookies=True)

        assert "x" in results["cookies_found"]
        assert results["cookies_found"]["x"] == "chrome"
        assert results["ytdlp_installed"] is True
        assert results["ytdlp_action"] == "already_installed"
        assert results["env_written"] is False
        assert results["browser_cookie_scan_attempted"] is True

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_no_cookies_found(self, mock_which, mock_extract, monkeypatch):
        """When no cookies found, results dict has empty cookies_found."""
        monkeypatch.setattr(setup_wizard, "os", _PosixOs())
        mock_extract.return_value = None
        mock_which.return_value = None

        config = {}
        results = setup_wizard.run_auto_setup(config)

        assert results["cookies_found"] == {}
        mock_extract.assert_not_called()
        assert results["browser_cookie_scan_attempted"] is False
        assert results["ytdlp_installed"] is False
        assert results["ytdlp_action"] == "no_homebrew"

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_cookie_extraction_exception(self, mock_which, mock_extract):
        """Cookie extraction raising an exception is handled gracefully."""
        mock_extract.side_effect = Exception("DB locked")
        mock_which.return_value = None

        config = {}
        results = setup_wizard.run_auto_setup(config, allow_browser_cookies=True)

        assert results["cookies_found"] == {}
        assert results["browser_cookie_scan_attempted"] is True

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_multiple_sources(self, mock_which, mock_extract):
        """Multiple cookie sources can be found."""
        def side_effect(browser, domain, cookie_names):
            if domain == ".x.com":
                return ({"auth_token": "abc", "ct0": "xyz"}, "firefox")
            elif domain == ".truthsocial.com":
                return ({"_session_id": "sess123"}, "firefox")
            return None

        mock_extract.side_effect = side_effect
        mock_which.return_value = None

        config = {}
        results = setup_wizard.run_auto_setup(config, allow_browser_cookies=True)

        assert results["cookies_found"]["x"] == "firefox"
        assert results["cookies_found"]["truthsocial"] == "firefox"

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_default_scan_order_is_chromium_first(self, mock_which, mock_extract):
        """U1: with FROM_BROWSER unset, the scan tries Chrome before Safari.

        Safari is the only X-cookie source needing Full Disk Access; Chrome
        reads via the Keychain with no FDA. The wizard must try the Chromium
        family first so the common macOS user does not hit the FDA dead-end.
        """
        tried = []

        def side_effect(browser, domain, cookie_names):
            tried.append(browser)
            return None  # never find cookies, so every browser is attempted

        mock_extract.side_effect = side_effect
        mock_which.return_value = None

        setup_wizard.run_auto_setup({}, allow_browser_cookies=True)

        # Order within the first domain's attempts must be chromium-first.
        assert "chrome" in tried and "safari" in tried
        assert tried.index("chrome") < tried.index("safari")
        assert tried.index("chrome") < tried.index("firefox")
        assert "opera" in tried
        assert tried.index("opera") < tried.index("firefox")
        assert tried.index("opera") < tried.index("safari")
        # And it must not route through the silent-first "auto" order.
        assert tried[0] == "chrome"

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_default_scan_includes_dia(self, mock_which, mock_extract):
        """The default scan list is hardcoded, so a new browser must be added here too.

        Runtime support alone is not enough: a first-run user whose only X
        session lives in Dia has no FROM_BROWSER set, so the wizard's own list
        is the only thing that decides whether Dia is ever probed.
        """
        tried = []

        def side_effect(browser, domain, cookie_names):
            tried.append(browser)
            return None

        mock_extract.side_effect = side_effect
        mock_which.return_value = None

        setup_wizard.run_auto_setup({}, allow_browser_cookies=True)

        assert "dia" in tried
        assert tried.index("dia") < tried.index("safari")
        assert "ardia" in tried
        assert tried.index("ardia") < tried.index("safari")


    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_official_only_host_skips_cookie_loop_for_every_domain(self, mock_which, mock_extract):
        """U6/R5: on an official-only host (LAST30DAYS_HOST=grok-bot) the
        consented cookie scan is skipped for X AND Truth Social, the result
        records a neutral note, and the CLI installs (yt-dlp) still run."""
        mock_extract.return_value = ({"auth_token": "abc", "ct0": "xyz"}, "chrome")
        mock_which.return_value = "/usr/local/bin/yt-dlp"

        config = {"LAST30DAYS_HOST": "grok-bot"}
        results = setup_wizard.run_auto_setup(config, allow_browser_cookies=True)

        mock_extract.assert_not_called()
        assert results["cookies_found"] == {}
        assert results["browser_cookie_scan_attempted"] is False
        assert results["cookie_note"] == "browser sessions are not read on this host"
        # The free CLI installs still run: the yt-dlp probe happened.
        assert any(call.args[:1] == ("yt-dlp",) for call in mock_which.call_args_list)
        assert results["ytdlp_installed"] is True
        assert results["ytdlp_action"] == "already_installed"

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_official_only_host_status_text_names_no_cookies(self, mock_which, mock_extract):
        """R4: the setup summary on an official-only host never names cookies."""
        mock_which.return_value = None
        results = setup_wizard.run_auto_setup(
            {"LAST30DAYS_HOST": "grok-bot"}, allow_browser_cookies=True
        )
        results["env_written"] = True  # what the CLI sets before rendering
        text = setup_wizard.get_setup_status_text(results)
        assert setup_wizard.OFFICIAL_HOST_COOKIE_NOTE in text
        assert "Configuration saved." in text
        lowered = text.lower()
        for banned in ("cookies", "cdp", "box-chrome", "bird", "auth_token", "ct0", "xquik", "browsers"):
            assert banned not in lowered, f"{banned!r} leaked into setup status text: {text!r}"

    def test_status_text_without_note_keeps_browser_tail(self):
        """R14: non-Grok hosts keep today's status tail byte for byte."""
        text = setup_wizard.get_setup_status_text({"env_written": True, "ytdlp_action": "already_installed"})
        assert "Configuration saved. Future runs will auto-detect your browsers." in text

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_bird_pin_on_official_only_host_re_enables_cookie_scan(self, mock_which, mock_extract):
        """KTD7: the exclusive LAST30DAYS_X_BACKEND=bird pin is the one path
        that re-enables discovery on an official-only host."""
        mock_extract.return_value = None
        mock_which.return_value = None
        config = {"LAST30DAYS_HOST": "grok-bot", "LAST30DAYS_X_BACKEND": "bird"}
        results = setup_wizard.run_auto_setup(config, allow_browser_cookies=True)
        assert mock_extract.called
        assert results["browser_cookie_scan_attempted"] is True
        assert "cookie_note" not in results

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_partial_pair_not_recorded_as_found(self, mock_which, mock_extract):
        """A partial X pair (lone ct0) is not a found source."""
        mock_extract.return_value = ({"ct0": "lone_ct0"}, "chrome")
        mock_which.return_value = None

        results = setup_wizard.run_auto_setup({}, allow_browser_cookies=True)

        assert results["cookies_found"] == {}
        assert results["browser_cookie_scan_attempted"] is True

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which")
    def test_partial_then_complete_records_complete_source(self, mock_which, mock_extract):
        """The scan keeps looking past a partial pair and records the
        browser that yielded the complete one."""
        def side_effect(browser, domain, cookie_names):
            if domain == ".x.com":
                if browser == "chrome":
                    return ({"ct0": "lone_ct0"}, "chrome")
                if browser == "firefox":
                    return ({"auth_token": "abc", "ct0": "xyz"}, "firefox")
            return None
        mock_extract.side_effect = side_effect
        mock_which.return_value = None

        config = {"FROM_BROWSER": "chrome,firefox"}
        results = setup_wizard.run_auto_setup(config, allow_browser_cookies=True)

        assert results["cookies_found"]["x"] == "firefox"


class TestYtdlpAutoInstall:
    """Tests for yt-dlp auto-install via Homebrew in run_auto_setup()."""

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_ytdlp_missing_brew_available_installs(self, mock_which, mock_subproc, mock_extract, monkeypatch):
        """yt-dlp missing + brew available (non-Windows) -> installs via brew."""
        monkeypatch.setattr(setup_wizard, "os", _PosixOs())
        def which_side_effect(cmd):
            if cmd == "yt-dlp":
                return None
            if cmd == "brew":
                return "/opt/homebrew/bin/brew"
            return None
        mock_which.side_effect = which_side_effect
        mock_subproc.return_value = MagicMock(returncode=0, stderr="")

        results = setup_wizard.run_auto_setup({})

        mock_subproc.assert_called_once_with(
            ["brew", "install", "yt-dlp"],
            capture_output=True, text=True, timeout=120,
        )
        assert results["ytdlp_installed"] is True
        assert results["ytdlp_action"] == "installed"

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which")
    def test_ytdlp_missing_brew_missing(self, mock_which, mock_extract, monkeypatch):
        """yt-dlp missing + brew missing (non-Windows) -> no_homebrew."""
        monkeypatch.setattr(setup_wizard, "os", _PosixOs())
        mock_which.return_value = None

        results = setup_wizard.run_auto_setup({})

        assert results["ytdlp_installed"] is False
        assert results["ytdlp_action"] == "no_homebrew"

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which")
    def test_ytdlp_missing_on_windows(self, mock_which, mock_extract, monkeypatch):
        """Regression for #904: yt-dlp missing on Windows -> pip guidance, no
        Homebrew attempt (Windows has no Homebrew and pip is the working path)."""
        monkeypatch.setattr(setup_wizard, "os", _NtOs())
        mock_which.return_value = None

        with patch("subprocess.run") as mock_subproc:
            results = setup_wizard.run_auto_setup({})
            mock_subproc.assert_not_called()

        assert results["ytdlp_installed"] is False
        assert results["ytdlp_action"] == "no_pip_windows"

        text = setup_wizard.get_setup_status_text(results)
        assert "pip install yt-dlp" in text
        assert "Homebrew" not in text
        assert "Scripts" in text

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which")
    def test_ytdlp_already_installed(self, mock_which, mock_extract):
        """yt-dlp already installed -> already_installed."""
        mock_which.return_value = "/usr/local/bin/yt-dlp"

        results = setup_wizard.run_auto_setup({})

        assert results["ytdlp_installed"] is True
        assert results["ytdlp_action"] == "already_installed"

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_brew_install_fails(self, mock_which, mock_subproc, mock_extract, monkeypatch):
        """brew install yt-dlp fails (non-Windows) -> install_failed with stderr."""
        monkeypatch.setattr(setup_wizard, "os", _PosixOs())
        def which_side_effect(cmd):
            if cmd == "yt-dlp":
                return None
            if cmd == "brew":
                return "/opt/homebrew/bin/brew"
            return None
        mock_which.side_effect = which_side_effect
        mock_subproc.return_value = MagicMock(returncode=1, stderr="Error: something broke")

        results = setup_wizard.run_auto_setup({})

        assert results["ytdlp_installed"] is False
        assert results["ytdlp_action"] == "install_failed"
        assert "something broke" in results["ytdlp_stderr"]


class TestDiggAutoInstall:
    """Tests for digg-pp-cli auto-install via npx in run_auto_setup()."""

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which")
    def test_digg_already_installed(self, mock_which, mock_extract):
        """digg-pp-cli already on PATH -> already_installed, no subprocess."""
        # yt-dlp missing + brew missing keeps the yt-dlp path subprocess-free;
        # digg-pp-cli present short-circuits before any npx call.
        def which_side_effect(cmd):
            return "/Users/me/go/bin/digg-pp-cli" if cmd == "digg-pp-cli" else None
        mock_which.side_effect = which_side_effect

        with patch("subprocess.run") as mock_subproc:
            results = setup_wizard.run_auto_setup({})
            mock_subproc.assert_not_called()

        assert results["digg_installed"] is True
        assert results["digg_action"] == "already_installed"

    # Redirect HOME/GOPATH so real ~/.local/bin or ~/go/bin digg-pp-cli on the
    # dev box does not make the binary look present during absence tests.
    # USERPROFILE too: Path.home() reads it on Windows, and the two must agree.
    @staticmethod
    def _empty_home(tmp_path, monkeypatch):
        monkeypatch.delenv("GOPATH", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which")
    def test_digg_no_npx(self, mock_which, mock_extract, tmp_path, monkeypatch):
        """digg-pp-cli missing + npx missing -> no_npx, no subprocess."""
        self._empty_home(tmp_path, monkeypatch)
        mock_which.return_value = None

        with patch("subprocess.run") as mock_subproc:
            results = setup_wizard.run_auto_setup({})
            mock_subproc.assert_not_called()

        assert results["digg_installed"] is False
        assert results["digg_action"] == "no_npx"

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_digg_install_succeeds(self, mock_which, mock_subproc, mock_extract, tmp_path, monkeypatch):
        """npx present + install succeeds + binary verifiable -> installed."""
        self._empty_home(tmp_path, monkeypatch)
        # First which("digg-pp-cli") (pre-install) -> None, npx -> present,
        # then post-install which("digg-pp-cli") -> resolves.
        calls = {"digg": 0}

        def which_side_effect(cmd):
            if cmd == "digg-pp-cli":
                calls["digg"] += 1
                return None if calls["digg"] == 1 else "/Users/me/go/bin/digg-pp-cli"
            if cmd == "npx":
                return "/opt/homebrew/bin/npx"
            return None
        mock_which.side_effect = which_side_effect
        mock_subproc.return_value = MagicMock(returncode=0, stderr="")

        results = setup_wizard.run_auto_setup({})

        # The wizard now also best-effort-installs the additional default-on
        # Printing Press sources (arxiv/techmeme/trustpilot), so digg is one of
        # several install calls rather than the only one. Argv[0] must be the
        # *resolved* npx path (mirroring shutil.which's return value), not the
        # bare "npx" string -- passing the bare name breaks Windows, where
        # shutil.which resolves PATHEXT (npx.CMD) but subprocess.run does not.
        mock_subproc.assert_any_call(
            ["/opt/homebrew/bin/npx", "-y", setup_wizard.PRINTING_PRESS_NPM, "install", "digg", "--cli-only"],
            capture_output=True, text=True, timeout=setup_wizard.DIGG_INSTALL_TIMEOUT,
        )
        assert results["digg_installed"] is True
        assert results["digg_action"] == "installed"

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_digg_install_uses_resolved_windows_npx_path(
        self, mock_which, mock_subproc, mock_extract, tmp_path, monkeypatch
    ):
        """Regression for #904: a Windows-style resolved npx path (PATHEXT
        resolution, e.g. npx.CMD) must be passed to subprocess.run verbatim --
        not the bare string "npx", which fails with WinError 2 on Windows
        because CreateProcess does not do PATHEXT resolution the way
        shutil.which does."""
        self._empty_home(tmp_path, monkeypatch)
        calls = {"digg": 0}
        windows_npx = r"C:\Program Files\nodejs\npx.CMD"

        def which_side_effect(cmd):
            if cmd == "digg-pp-cli":
                calls["digg"] += 1
                return None if calls["digg"] == 1 else r"C:\Users\me\.local\bin\digg-pp-cli"
            if cmd == "npx":
                return windows_npx
            return None
        mock_which.side_effect = which_side_effect
        mock_subproc.return_value = MagicMock(returncode=0, stderr="")

        results = setup_wizard.run_auto_setup({})

        mock_subproc.assert_any_call(
            [windows_npx, "-y", setup_wizard.PRINTING_PRESS_NPM, "install", "digg", "--cli-only"],
            capture_output=True, text=True, timeout=setup_wizard.DIGG_INSTALL_TIMEOUT,
        )
        assert results["digg_installed"] is True
        assert results["digg_action"] == "installed"

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_digg_install_fails_nonzero(self, mock_which, mock_subproc, mock_extract, tmp_path, monkeypatch):
        """npx install returns non-zero -> install_failed with stderr."""
        self._empty_home(tmp_path, monkeypatch)
        def which_side_effect(cmd):
            return "/opt/homebrew/bin/npx" if cmd == "npx" else None
        mock_which.side_effect = which_side_effect
        mock_subproc.return_value = MagicMock(returncode=1, stderr="npm ERR! boom")

        results = setup_wizard.run_auto_setup({})

        assert results["digg_installed"] is False
        assert results["digg_action"] == "install_failed"
        assert "boom" in results["digg_stderr"]

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which")
    def test_digg_prior_install_off_path(self, mock_which, mock_extract, tmp_path, monkeypatch):
        """pp-digg CLI at ~/.local/bin but not on PATH -> installed_off_path, no npx."""
        self._empty_home(tmp_path, monkeypatch)
        local_bin = tmp_path / ".local" / "bin"
        local_bin.mkdir(parents=True)
        binary = local_bin / "digg-pp-cli"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        mock_which.return_value = None

        with patch("subprocess.run") as mock_subproc:
            results = setup_wizard.run_auto_setup({})
            mock_subproc.assert_not_called()

        assert results["digg_installed"] is False
        assert results["digg_action"] == "installed_off_path"
        assert results["digg_path"] == str(binary)

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_digg_install_zero_but_not_on_path(self, mock_which, mock_subproc, mock_extract, tmp_path, monkeypatch):
        """rc=0, binary at $HOME/.local/bin but not on PATH -> installed_off_path."""
        self._empty_home(tmp_path, monkeypatch)
        def which_side_effect(cmd):
            return "/opt/homebrew/bin/npx" if cmd == "npx" else None
        mock_which.side_effect = which_side_effect

        local_bin = tmp_path / ".local" / "bin"

        def fake_install(*args, **kwargs):
            local_bin.mkdir(parents=True, exist_ok=True)
            binary = local_bin / "digg-pp-cli"
            binary.write_text("#!/bin/sh\n")
            binary.chmod(0o755)
            return MagicMock(returncode=0, stderr="")
        mock_subproc.side_effect = fake_install

        results = setup_wizard.run_auto_setup({})

        assert results["digg_installed"] is False
        assert results["digg_action"] == "installed_off_path"
        assert results["digg_path"] == str(local_bin / "digg-pp-cli")

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("subprocess.run")
    @patch("shutil.which")
    def test_digg_install_timeout_does_not_raise(self, mock_which, mock_subproc, mock_extract, tmp_path, monkeypatch):
        """subprocess raising (e.g. timeout) -> install_failed, no exception escapes."""
        self._empty_home(tmp_path, monkeypatch)
        def which_side_effect(cmd):
            return "/opt/homebrew/bin/npx" if cmd == "npx" else None
        mock_which.side_effect = which_side_effect
        mock_subproc.side_effect = subprocess.TimeoutExpired(cmd="npx", timeout=300)

        results = setup_wizard.run_auto_setup({})

        assert results["digg_installed"] is False
        assert results["digg_action"] == "install_failed"


class TestDiggUpgrade:
    """A Digg helper already on PATH but older than the engine can call is
    upgraded by re-running the pinned catalog install. No real npx runs: the
    version exec and the install subprocess are both stubbed."""

    DIGG = "/Users/me/.local/bin/digg-pp-cli"
    NPX = "/opt/homebrew/bin/npx"

    def _run(self, monkeypatch, *, before, after=None, npx=True, rc=0, stderr=""):
        from lib import health

        state = {"installed": False}
        installs = []

        def fake_which(name, *args, **kwargs):
            if name == "digg-pp-cli":
                return self.DIGG
            if name == "npx":
                return self.NPX if npx else None
            return None

        def fake_version(cmd, **kwargs):
            line = after if state["installed"] else before
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=line + "\n", stderr="")

        def fake_install(cmd, **kwargs):
            installs.append(cmd)
            if rc == 0:
                state["installed"] = True
            return MagicMock(returncode=rc, stderr=stderr)

        monkeypatch.setattr(setup_wizard.shutil, "which", fake_which)
        monkeypatch.setattr(health.subproc, "run_with_timeout", fake_version)
        monkeypatch.setattr(setup_wizard.subprocess, "run", fake_install)
        return setup_wizard._install_digg_cli(), installs

    def test_old_digg_is_upgraded(self, monkeypatch):
        (active, action, stderr, off_path), installs = self._run(
            monkeypatch, before="digg-pp-cli 2026.7.1", after="digg-pp-cli 2026.11.1",
        )
        assert (active, action, off_path) == (True, "upgraded", "")
        assert installs == [
            [self.NPX, "-y", setup_wizard.PRINTING_PRESS_NPM, "install", "digg", "--cli-only"]
        ]

    def test_digg_at_the_minimum_is_left_alone(self, monkeypatch):
        from lib import health

        minimum = ".".join(str(n) for n in health.MIN_HELPER_VERSIONS["digg-pp-cli"])
        (active, action, _, _), installs = self._run(monkeypatch, before=f"digg-pp-cli {minimum}")
        assert (active, action) == (True, "already_installed")
        assert installs == []

    def test_unreadable_digg_version_is_never_upgraded(self, monkeypatch):
        (active, action, _, _), installs = self._run(monkeypatch, before="digg-pp-cli dev")
        assert (active, action) == (True, "already_installed")
        assert installs == []

    def test_failed_upgrade_keeps_the_old_helper_present(self, monkeypatch):
        (active, action, stderr, _), installs = self._run(
            monkeypatch, before="digg-pp-cli 2026.7.1", rc=1, stderr="npm ERR! boom",
        )
        assert active is True  # the older helper is still on PATH
        assert action == "install_failed"
        assert "boom" in stderr
        assert len(installs) == 1

    def test_upgrade_that_leaves_an_old_copy_on_path_is_not_upgraded(self, monkeypatch):
        (active, action, stderr, _), installs = self._run(
            monkeypatch, before="digg-pp-cli 2026.7.1", after="digg-pp-cli 2026.7.1",
        )
        assert (active, action) == (True, "install_failed")
        assert "older" in stderr

    def test_upgrade_whose_new_version_cannot_be_read_is_not_upgraded(self, monkeypatch):
        (active, action, stderr, _), installs = self._run(
            monkeypatch, before="digg-pp-cli 2026.7.1", after="digg-pp-cli dev",
        )
        assert (active, action) == (True, "install_failed")
        assert "could not be read" in stderr
        assert len(installs) == 1

    def test_no_npx_reports_the_outdated_helper_with_the_manual_command(self, monkeypatch):
        (active, action, _, _), installs = self._run(
            monkeypatch, before="digg-pp-cli 2026.7.1", npx=False,
        )
        assert (active, action) == (True, "no_npx")
        assert installs == []
        text = setup_wizard.get_setup_status_text({
            "cookies_found": {}, "ytdlp_action": "already_installed",
            "digg_installed": True, "digg_action": "no_npx", "env_written": False,
        })
        assert setup_wizard.DIGG_INSTALL_CMD in text
        assert "older" in text
        assert "not installed" not in text

    def test_status_text_upgraded(self):
        text = setup_wizard.get_setup_status_text({
            "cookies_found": {}, "ytdlp_action": "already_installed",
            "digg_installed": True, "digg_action": "upgraded", "env_written": False,
        })
        assert "Upgraded Digg CLI" in text

    def test_status_text_failed_upgrade_names_the_older_helper(self):
        text = setup_wizard.get_setup_status_text({
            "cookies_found": {}, "ytdlp_action": "already_installed",
            "digg_installed": True, "digg_action": "install_failed", "env_written": False,
        })
        assert "upgrade failed" in text
        assert setup_wizard.DIGG_INSTALL_CMD in text

    def test_digg_install_command_uses_the_shared_upgrade_command(self):
        from lib import health

        assert setup_wizard.DIGG_INSTALL_CMD == health.helper_upgrade_cmd("digg")
        assert setup_wizard.PRINTING_PRESS_NPM is health.PRINTING_PRESS_NPM


class TestWriteSetupConfig:
    """Tests for write_setup_config()."""

    def test_creates_new_env_file(self):
        """Creates .env with SETUP_COMPLETE; omits FROM_BROWSER when unspecified.

        With no detected browser we must NOT pin FROM_BROWSER=auto, because
        that makes every later run probe Chrome and re-trigger the macOS
        Keychain prompt. Leaving it unset applies the safe Firefox/Safari
        default instead.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / "subdir" / ".env"

            result = setup_wizard.write_setup_config(env_path)

            assert result is True
            assert env_path.exists()
            content = env_path.read_text()
            assert "SETUP_COMPLETE=true" in content
            assert "FROM_BROWSER" not in content

    def test_appends_to_existing_file(self):
        """Appends to existing .env without overwriting keys."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("XAI_API_KEY=my-key\nAUTH_TOKEN=tok123\n")

            result = setup_wizard.write_setup_config(env_path)

            assert result is True
            content = env_path.read_text()
            # Original keys preserved
            assert "XAI_API_KEY=my-key" in content
            assert "AUTH_TOKEN=tok123" in content
            # SETUP_COMPLETE appended; FROM_BROWSER omitted (no browser detected)
            assert "SETUP_COMPLETE=true" in content
            assert "FROM_BROWSER" not in content

    def test_does_not_overwrite_existing_keys(self):
        """If SETUP_COMPLETE or FROM_BROWSER already exist, don't duplicate."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("SETUP_COMPLETE=true\nFROM_BROWSER=firefox\n")

            result = setup_wizard.write_setup_config(env_path)

            assert result is True
            content = env_path.read_text()
            # Should only appear once
            assert content.count("SETUP_COMPLETE") == 1
            assert content.count("FROM_BROWSER") == 1
            # Original value preserved
            assert "FROM_BROWSER=firefox" in content

    def test_custom_from_browser_value(self):
        """Custom from_browser value is written."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"

            result = setup_wizard.write_setup_config(env_path, from_browser="chrome")

            assert result is True
            content = env_path.read_text()
            assert "FROM_BROWSER=chrome" in content

    def test_creates_parent_directories(self):
        """Creates parent directories if they don't exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / "a" / "b" / "c" / ".env"

            result = setup_wizard.write_setup_config(env_path)

            assert result is True
            assert env_path.exists()

    def test_handles_file_without_trailing_newline(self):
        """Appends correctly when existing file has no trailing newline."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("EXISTING_KEY=value")  # no trailing newline

            result = setup_wizard.write_setup_config(env_path, from_browser="firefox")

            assert result is True
            content = env_path.read_text()
            # Should have newline separator
            lines = content.strip().split("\n")
            assert len(lines) == 3
            assert lines[0] == "EXISTING_KEY=value"
            assert "SETUP_COMPLETE=true" in lines[1]


class TestWriteApiKey:
    """Tests for write_api_key() — persisting the ScrapeCreators signup key."""

    def test_writes_key_with_secret_permissions(self):
        """Key is written and the file is 0o600 (owner read/write only)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / "subdir" / ".env"

            result = setup_wizard.write_api_key(env_path, "sc_live_abcdef123456")

            assert result is True
            assert env_path.exists()
            assert "SCRAPECREATORS_API_KEY=sc_live_abcdef123456" in env_path.read_text()
            assert (env_path.stat().st_mode & 0o777) == 0o600

    def test_value_round_trips_through_env_loader(self):
        """Persisted key reloads to the exact original value."""
        from lib import env as env_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"

            setup_wizard.write_api_key(env_path, "sc_live_abcdef123456")

            loaded = env_mod.load_env_file(env_path)
            assert loaded["SCRAPECREATORS_API_KEY"] == "sc_live_abcdef123456"

    def test_idempotent_when_key_already_present(self):
        """If the key already exists, do not duplicate or overwrite it."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("SCRAPECREATORS_API_KEY=existing_key\n")

            result = setup_wizard.write_api_key(env_path, "sc_new_value")

            assert result is True
            content = env_path.read_text()
            assert content.count("SCRAPECREATORS_API_KEY") == 1
            assert "existing_key" in content
            assert "sc_new_value" not in content

    def test_appends_without_clobbering_other_keys(self):
        """Existing unrelated keys are preserved."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("SETUP_COMPLETE=true\nFROM_BROWSER=firefox\n")

            setup_wizard.write_api_key(env_path, "sc_key_xyz")

            content = env_path.read_text()
            assert "SETUP_COMPLETE=true" in content
            assert "FROM_BROWSER=firefox" in content
            assert "SCRAPECREATORS_API_KEY=sc_key_xyz" in content

    def test_value_with_whitespace_is_quoted(self):
        """A pathological value with whitespace is quoted so it round-trips."""
        from lib import env as env_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"

            setup_wizard.write_api_key(env_path, "key with space")

            content = env_path.read_text()
            assert 'SCRAPECREATORS_API_KEY="key with space"' in content
            assert env_mod.load_env_file(env_path)["SCRAPECREATORS_API_KEY"] == "key with space"

    def test_empty_key_returns_false_and_writes_nothing(self):
        """An empty api_key persists nothing and reports failure."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"

            assert setup_wizard.write_api_key(env_path, "") is False
            assert not env_path.exists()

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root can write into a 0500 directory, so the test cannot fail as root")
    def test_unwritable_target_returns_false(self):
        """Unwritable target dir -> False, no exception escapes."""
        with tempfile.TemporaryDirectory() as tmpdir:
            ro_dir = Path(tmpdir) / "ro"
            ro_dir.mkdir()
            ro_dir.chmod(0o500)  # no write
            try:
                result = setup_wizard.write_api_key(ro_dir / "sub" / ".env", "sc_key")
                assert result is False
            finally:
                ro_dir.chmod(0o700)  # restore so tempdir cleanup succeeds


class TestMaskApiKey:
    """Tests for mask_api_key() — non-secret display form."""

    def test_masks_long_key(self):
        masked = setup_wizard.mask_api_key("sc_live_abcdef123456")
        assert "abcdef" not in masked
        assert masked.endswith("3456")
        assert masked.startswith("sc_")

    def test_short_key_collapses_to_placeholder(self):
        assert setup_wizard.mask_api_key("short") == "sc_…"

    def test_empty_key_collapses_to_placeholder(self):
        assert setup_wizard.mask_api_key("") == "sc_…"


class TestCookieExtractionBrowsers:
    """Tests for env.cookie_extraction_browsers() — the shared browser policy."""

    def test_default_disables_extraction(self):
        """FROM_BROWSER unset -> no browser-cookie reads."""
        from lib import env
        browsers = env.cookie_extraction_browsers({})
        assert browsers == []

    def test_off_disables_extraction(self):
        from lib import env
        assert env.cookie_extraction_browsers({"FROM_BROWSER": "off"}) == []

    def test_auto_opts_into_chrome(self):
        from lib import env
        assert "chrome" in env.cookie_extraction_browsers({"FROM_BROWSER": "auto"})

    def test_specific_browser(self):
        from lib import env
        assert env.cookie_extraction_browsers({"FROM_BROWSER": "chrome"}) == ["chrome"]


class TestWizardDoesNotProbeChromeByDefault:
    """Regression: first-run setup must not silently read Chrome cookies."""

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which", return_value=None)
    def test_default_run_never_requests_chrome(self, _mock_which, mock_extract):
        setup_wizard.run_auto_setup({})
        requested_browsers = {call.args[0] for call in mock_extract.call_args_list}
        assert requested_browsers == set()

    @patch("lib.cookie_extract.extract_cookies_with_source", return_value=None)
    @patch("shutil.which", return_value=None)
    def test_from_browser_auto_does_request_chrome(self, _mock_which, mock_extract):
        setup_wizard.run_auto_setup({"FROM_BROWSER": "auto"}, allow_browser_cookies=True)
        requested_browsers = {call.args[0] for call in mock_extract.call_args_list}
        assert "chrome" in requested_browsers

    @patch("lib.cookie_extract.extract_cookies_with_source")
    @patch("shutil.which", return_value=None)
    def test_from_browser_off_skips_extraction(self, _mock_which, mock_extract):
        results = setup_wizard.run_auto_setup({"FROM_BROWSER": "off"})
        mock_extract.assert_not_called()
        assert results["cookies_found"] == {}


class TestGetSetupStatusText:
    """Tests for get_setup_status_text()."""

    def test_with_cookies_and_ytdlp(self):
        """Status text mentions found cookies and yt-dlp."""
        results = {
            "cookies_found": {"x": "chrome"},
            "browser_cookie_scan_attempted": True,
            "ytdlp_installed": True,
            "ytdlp_action": "already_installed",
            "env_written": True,
        }
        text = setup_wizard.get_setup_status_text(results)
        assert "X cookies found in chrome" in text
        assert "yt-dlp already installed" in text
        assert "Configuration saved" in text

    def test_skipped_cookie_scan_does_not_claim_x_is_missing(self):
        """A consent-safe skip reports setup work without an X unlock nudge."""
        results = {
            "cookies_found": {},
            "browser_cookie_scan_attempted": False,
            "ytdlp_installed": False,
            "ytdlp_action": "no_homebrew",
            "env_written": False,
        }
        text = setup_wizard.get_setup_status_text(results)
        assert "browser cookies" not in text.lower()
        assert "X/Twitter" not in text
        assert "Install Homebrew first" in text

    def test_consented_scan_with_no_match_shows_manual_alternative(self):
        for firefox in (False, True):
            results = {"cookies_found": {}, "browser_cookie_scan_attempted": True,
                       "firefox_scanned": firefox, "ytdlp_action": "already_installed"}
            text = setup_wizard.get_setup_status_text(results)
            assert "No complete X login" in text
            assert "AUTH_TOKEN and CT0" in text
            assert ("Firefox permanent private browsing" in text) == firefox
            for changes in ({"browser_cookie_scan_attempted": False},
                            {"cookies_found": {"x": "firefox"}}):
                other = setup_wizard.get_setup_status_text({**results, **changes})
                assert "No complete X login" not in other
                assert "AUTH_TOKEN and CT0" not in other
                assert "Firefox permanent private browsing" not in other

    def test_consented_permission_denial_reports_x_and_safe_alternatives(self):
        with patch(
            "lib.cookie_extract.extract_cookies_with_source",
            side_effect=PermissionError(1, "Operation not permitted", "/private/secret/Cookies"),
        ), patch("shutil.which", return_value=None):
            results = setup_wizard.run_auto_setup(
                {"FROM_BROWSER": "edge"}, allow_browser_cookies=True
            )
        assert results["cookies_found"] == {}
        assert results["x_cookie_access_denied"] == ["edge"]
        text = setup_wizard.get_setup_status_text(results)
        assert "permission denied" in text.lower()
        assert "edge" in text
        assert "AUTH_TOKEN" in text and "CT0" in text
        assert "XAI_API_KEY" in text
        assert "/private/secret" not in text

    def test_missing_cookies_do_not_record_permission_denial(self):
        with patch(
            "lib.cookie_extract.extract_cookies_with_source", return_value=None
        ), patch("shutil.which", return_value=None):
            results = setup_wizard.run_auto_setup(
                {"FROM_BROWSER": "edge"}, allow_browser_cookies=True
            )
        assert results["x_cookie_access_denied"] == []

    def test_complete_pair_from_another_browser_supersedes_denial(self):
        def extract(browser, domain, _cookie_names):
            if browser == "edge":
                raise PermissionError(1, "Operation not permitted", "/private/Cookies")
            if browser == "firefox" and domain == ".x.com":
                return ({"auth_token": "dummy-auth", "ct0": "dummy-ct0"}, "firefox")
            return None

        with patch(
            "lib.cookie_extract.extract_cookies_with_source", side_effect=extract
        ), patch("shutil.which", return_value=None):
            results = setup_wizard.run_auto_setup(
                {"FROM_BROWSER": "edge,firefox"}, allow_browser_cookies=True
            )
        assert results["cookies_found"]["x"] == "firefox"
        assert results["x_cookie_access_denied"] == []

    def test_other_source_success_does_not_clear_x_denial(self):
        def extract(browser, domain, _cookie_names):
            if domain == ".x.com" and browser == "edge":
                raise PermissionError(1, "Operation not permitted", "/private/Cookies")
            if domain == ".truthsocial.com" and browser == "chrome":
                return ({"_session_id": "dummy-session"}, "chrome")
            return None

        with patch(
            "lib.cookie_extract.extract_cookies_with_source", side_effect=extract
        ), patch("shutil.which", return_value=None):
            results = setup_wizard.run_auto_setup({}, allow_browser_cookies=True)
        assert results["cookies_found"] == {"truthsocial": "chrome"}
        assert results["x_cookie_access_denied"] == ["edge"]

    def test_last_setup_denial_marker_is_replaced_after_success(self, tmp_path):
        env_path = tmp_path / ".env"
        assert setup_wizard.write_setup_config(
            env_path, browser_consent=True, x_cookie_access_denied="edge"
        )
        assert setup_wizard.write_setup_config(
            env_path, browser_consent=True, x_cookie_access_denied="none"
        )
        content = env_path.read_text()
        assert "LAST30DAYS_X_COOKIE_ACCESS_DENIED=none" in content
        assert "LAST30DAYS_X_COOKIE_ACCESS_DENIED=edge" not in content

    def test_status_text_installed(self):
        """Status text for freshly installed yt-dlp."""
        results = {
            "cookies_found": {},
            "ytdlp_installed": True,
            "ytdlp_action": "installed",
            "env_written": False,
        }
        text = setup_wizard.get_setup_status_text(results)
        assert "Installed yt-dlp via Homebrew" in text

    def test_status_text_install_failed(self):
        """Status text for failed yt-dlp install."""
        results = {
            "cookies_found": {},
            "ytdlp_installed": False,
            "ytdlp_action": "install_failed",
            "env_written": False,
        }
        text = setup_wizard.get_setup_status_text(results)
        assert "yt-dlp install failed" in text
        assert "manually" in text

    def test_status_text_digg_installed(self):
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "installed", "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "Installed Digg CLI" in text
        assert "AI" not in text

    def test_status_text_digg_already_installed(self):
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "already_installed", "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "Digg CLI already installed" in text
        assert "AI" not in text

    def test_status_text_digg_install_failed(self):
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "install_failed", "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "Digg CLI install failed" in text
        assert "printing-press-library" in text

    def test_status_text_digg_installed_off_path(self):
        home = Path.home()
        digg_path = str(home / ".local" / "bin" / "digg-pp-cli")
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "installed_off_path",
                   "digg_path": digg_path,
                   "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "not on PATH" in text
        expected = str(home / ".local" / "bin") if os.name == "nt" else "$HOME/.local/bin"
        assert f"add {expected} to PATH" in text
        assert "now active" not in text.lower()

    def test_status_text_digg_installed_off_path_legacy_go_bin(self):
        """The PATH hint names the Go installation directory."""
        home = Path.home()
        digg_path = str(home / "go" / "bin" / "digg-pp-cli")
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "installed_off_path",
                   "digg_path": digg_path,
                   "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        expected = str(home / "go" / "bin") if os.name == "nt" else "$HOME/go/bin"
        assert f"add {expected} to PATH" in text
        assert ".local/bin" not in text

    def test_status_text_digg_installed_off_path_missing_path(self):
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "installed_off_path",
                   "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "not on PATH" in text
        assert "add its install directory to PATH" in text

    def test_status_text_digg_installed_off_path_empty_path(self):
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "installed_off_path",
                   "digg_path": "",
                   "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "add its install directory to PATH" in text

    def test_digg_bin_dir_hint_windows_returns_absolute_parent(self):
        home = Path.home()
        digg_path = str(home / ".local" / "bin" / "digg-pp-cli")
        expected = str(home / ".local" / "bin")
        with patch.object(setup_wizard.os, "name", "nt"):
            assert setup_wizard._digg_bin_dir_hint(digg_path) == expected

    def test_status_text_digg_no_npx(self):
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "digg_action": "no_npx", "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "Digg CLI not installed" in text

    def test_status_text_digg_absent_key_renders(self):
        """No digg_action key (defensive) -> no Digg line, no error."""
        results = {"cookies_found": {}, "ytdlp_action": "already_installed",
                   "env_written": False}
        text = setup_wizard.get_setup_status_text(results)
        assert "Digg" not in text


class TestSetupSubcommand:
    """Tests for setup dispatch through the production entrypoint."""

    def test_permission_denial_reaches_cli_and_saved_doctor_marker(self, tmp_path, capsys):
        env_path = tmp_path / ".env"
        results = {
            "cookies_found": {},
            "x_cookie_access_denied": ["edge"],
            "browser_cookie_scan_attempted": True,
            "ytdlp_action": "already_installed",
        }
        with patch.object(sys, "argv", ["last30days", "setup", "--allow-browser-cookies"]), patch.object(
            cli.env, "get_config", return_value={"FROM_BROWSER": "edge"}
        ), patch.object(cli.env, "CONFIG_FILE", env_path), patch.object(
            setup_wizard, "run_auto_setup", return_value=results
        ):
            assert cli.main() == 0
        notice = capsys.readouterr().err
        assert "permission denied" in notice.lower()
        assert "edge" in notice
        assert "LAST30DAYS_X_COOKIE_ACCESS_DENIED=edge" in env_path.read_text()

    def test_no_scan_preserves_last_consented_denial(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("LAST30DAYS_X_COOKIE_ACCESS_DENIED=edge\n")
        results = {
            "cookies_found": {},
            "x_cookie_access_denied": [],
            "browser_cookie_scan_attempted": False,
            "ytdlp_action": "already_installed",
        }
        with patch.object(sys, "argv", ["last30days", "setup"]), patch.object(
            cli.env, "get_config",
            return_value={"LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge"},
        ), patch.object(cli.env, "CONFIG_FILE", env_path), patch.object(
            setup_wizard, "run_auto_setup", return_value=results
        ):
            assert cli.main() == 0
        assert "LAST30DAYS_X_COOKIE_ACCESS_DENIED=edge" in env_path.read_text()

    def test_explicit_browser_off_with_consent_does_not_clear_last_denial(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("LAST30DAYS_X_COOKIE_ACCESS_DENIED=edge\nFROM_BROWSER=off\n")
        with patch.object(sys, "argv", ["last30days", "setup", "--allow-browser-cookies"]), patch.object(
            cli.env, "get_config",
            return_value={"FROM_BROWSER": "off", "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge"},
        ), patch.object(cli.env, "CONFIG_FILE", env_path), patch(
            "lib.cookie_extract.extract_cookies_with_source",
            side_effect=AssertionError("browser read despite FROM_BROWSER=off"),
        ), patch.object(setup_wizard, "_install_digg_cli", return_value=(False, "no_npx", "", None)), patch.object(
            setup_wizard, "install_default_pp_sources", return_value={}
        ), patch("shutil.which", return_value=None):
            assert cli.main() == 0
        content = env_path.read_text()
        assert "LAST30DAYS_X_COOKIE_ACCESS_DENIED=edge" in content
        assert "BROWSER_CONSENT=true" in content

    def test_setup_detected_as_topic(self, capsys):
        with patch.object(sys, "argv", ["last30days", "setup"]), patch.object(
            cli.env, "get_config", return_value={}
        ), patch.object(setup_wizard, "run_auto_setup", return_value={}) as setup, patch.object(
            setup_wizard, "write_setup_config", return_value=True
        ) as write_config, patch.object(
            setup_wizard, "get_setup_status_text", return_value="setup-completed-sentinel"
        ), patch.object(cli.pipeline, "run") as research:
            assert cli.main() == 0
        setup.assert_called_once_with({}, allow_browser_cookies=False)
        write_config.assert_called_once()
        research.assert_not_called()
        assert "setup-completed-sentinel" in capsys.readouterr().err

    def test_normal_topic_not_setup(self):
        with patch.object(sys, "argv", ["last30days", "AI", "setup", "tools", "--mock"]), patch.object(
            cli.env, "get_config", return_value={}
        ), patch.object(setup_wizard, "run_auto_setup", return_value={}) as setup, patch.object(
            setup_wizard, "write_setup_config", return_value=True
        ), patch.object(setup_wizard, "get_setup_status_text", return_value="setup-sentinel"), patch.object(
            cli.pipeline, "diagnose", side_effect=RuntimeError("research-path-sentinel")
        ) as research:
            with pytest.raises(RuntimeError, match="research-path-sentinel"):
                cli.main()
        research.assert_called_once()
        setup.assert_not_called()


class TestBrightDataStatusHonesty:
    """U5/R11: setup must never claim active unless the engine gate passes."""

    def _patched(self, *, installed, credentialed, off_path=None):
        available = installed and credentialed
        return (
            patch.object(setup_wizard.brightdata, "is_installed", return_value=installed),
            patch.object(setup_wizard.brightdata, "has_credentials", return_value=credentialed),
            patch.object(setup_wizard.brightdata, "is_available", return_value=available),
            patch.object(setup_wizard, "_brightdata_off_path_binary", return_value=off_path),
        )

    def test_on_path_and_credentialed_reports_engine_active(self):
        a, b, c, d = self._patched(installed=True, credentialed=True)
        with a, b, c, d:
            status = setup_wizard.brightdata_status({})
        assert status["action"] == "already_installed"
        assert status["authenticated"] is True
        assert status["engine_active"] is True

    def test_on_path_without_credentials_is_not_active_and_names_login(self):
        a, b, c, d = self._patched(installed=True, credentialed=False)
        with a, b, c, d:
            status = setup_wizard.brightdata_status({})
        assert status["action"] == "already_installed"
        assert status["authenticated"] is False
        assert status["engine_active"] is False
        assert "brightdata login" in status["hint"]

    def test_off_path_binary_is_reported_with_its_path(self):
        """The Hermes/OpenClaw failure mode: on disk, invisible to the engine."""
        a, b, c, d = self._patched(
            installed=False, credentialed=True, off_path="/Users/x/.npm-global/bin/brightdata"
        )
        with a, b, c, d:
            status = setup_wizard.brightdata_status({})
        assert status["action"] == "installed_off_path"
        assert status["engine_active"] is False
        assert status["path"] == "/Users/x/.npm-global/bin/brightdata"
        assert "PATH" in status["hint"]

    def test_absent_binary_recommends_but_never_installs(self):
        a, b, c, d = self._patched(installed=False, credentialed=False)
        with a, b, c, d, patch.object(setup_wizard.subprocess, "run") as run:
            status = setup_wizard.brightdata_status({})
        assert status["action"] == "not_installed"
        assert status["engine_active"] is False
        run.assert_not_called()

    def test_brightdata_is_excluded_from_auto_installed_pp_sources(self):
        slugs = {slug for _, slug, _ in setup_wizard.PP_DEFAULT_SOURCES}
        assert "brightdata" not in slugs


class TestBrightDataSetupSurface:
    """The three states must be visible somewhere, or the honesty is moot."""

    def _text(self, status):
        return setup_wizard.get_setup_status_text({
            "cookies_found": {}, "ytdlp_installed": True,
            "ytdlp_action": "already_installed", "digg_installed": True,
            "digg_action": "already_installed", "pp_sources": {},
            "brightdata": status, "env_written": False,
        })

    def test_active_state_is_reported(self):
        text = self._text({"action": "already_installed", "engine_active": True})
        assert "Bright Data CLI ready" in text

    def test_installed_but_not_logged_in_names_the_fix(self):
        text = self._text({"action": "already_installed", "engine_active": False})
        assert "brightdata login" in text

    def test_off_path_reports_the_path_and_the_fix(self):
        text = self._text({
            "action": "installed_off_path", "engine_active": False,
            "path": "/Users/x/.npm-global/bin/brightdata",
        })
        assert "/Users/x/.npm-global/bin/brightdata" in text
        assert "PATH" in text

    def test_absent_offers_the_install_command_without_running_it(self):
        text = self._text({"action": "not_installed", "engine_active": False})
        assert "npm i -g @brightdata/cli" in text


def _device_code_response(interval):
    """Build a mocked urlopen context manager yielding a device/code payload."""
    resp_data = {
        "device_code": "dc-123",
        "user_code": "ABCD-1234",
        "verification_uri": "https://github.com/login/device",
        "interval": interval,
    }
    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(resp_data).encode()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)
    return mock_resp


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
@pytest.mark.parametrize("existing", [False, True])
def test_github_device_handle_is_private_before_writing(tmp_path, existing):
    path = tmp_path / ".github-device-handle.json"
    if existing:
        path.write_text("old handle " * 100)
        path.chmod(0o644)
    public = {"status": "awaiting_authorization", "user_code": "ABCD-1234"}
    handle = {"device_code": "dummy-device-code", "interval": 5}
    modes_at_open = []
    real_open = io.open

    def observe_open(*args, **kwargs):
        stream = real_open(*args, **kwargs)
        if "w" in stream.mode:
            modes_at_open.append(os.fstat(stream.fileno()).st_mode & 0o777)
        return stream

    old_umask = os.umask(0o022)
    try:
        with patch.object(setup_wizard, "_start_device_flow", return_value=(public, handle)), \
             patch.object(setup_wizard, "_device_handle_path", return_value=path), \
             patch("io.open", side_effect=observe_open):
            result = setup_wizard.run_github_start()
    finally:
        os.umask(old_umask)

    assert result == public
    assert modes_at_open == [0o600]
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text()) == handle


class TestDeviceIntervalClamp:
    """Server-controlled poll intervals are clamped to [1, 30] before use."""

    @pytest.mark.parametrize("server,expected", [
        (0, 5),
        (-5, 1),
        (3600, 30),
        ("abc", 5),
        (None, 5),
        ("7", 7),
    ])
    @patch("lib.setup_wizard.urlopen")
    def test_run_device_auth_clamps_server_interval(
        self, mock_urlopen, server, expected
    ):
        """run_device_auth never returns 0/negative/huge/non-numeric intervals."""
        mock_urlopen.return_value = _device_code_response(server)

        result = setup_wizard.run_device_auth()

        assert result is not None
        assert result[3] == expected

    @pytest.mark.parametrize("stored,expected", [
        (0, 5),
        (-10, 1),
        (9999, 30),
        ("junk", 5),
    ])
    @patch("lib.setup_wizard._device_handle_path")
    @patch("lib.setup_wizard.fetch_api_key")
    @patch("lib.setup_wizard.poll_device_auth")
    def test_run_github_poll_clamps_stored_interval(
        self, mock_poll, mock_fetch, mock_handle, tmp_path, stored, expected
    ):
        """A poisoned persisted handle (or server value) cannot hot-loop,
        crash, or sail past the timeout via time.sleep(interval)."""
        handle = tmp_path / "h.json"
        handle.write_text(json.dumps(
            {"device_code": "dc", "interval": stored, "user_code": "ABCD-1234"}
        ))
        mock_handle.return_value = handle
        mock_poll.return_value = "tok"
        mock_fetch.return_value = {"ok": True, "api_key": "sc_k"}

        result = setup_wizard.run_github_poll(timeout=1)

        assert result["status"] == "success"
        assert mock_poll.call_args[0][1] == expected

    @pytest.mark.parametrize("raw,expected", [
        (0, 5),
        (-5, 1),
        (3600, 30),
    ])
    @patch("lib.setup_wizard.urlopen")
    @patch("lib.setup_wizard.time.sleep")
    def test_poll_device_auth_clamps_own_interval(
        self, mock_sleep, mock_urlopen, raw, expected
    ):
        """poll_device_auth validates its own interval even when a caller
        passes 0/negative/huge straight through."""
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"access_token": "tok"}).encode()
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert setup_wizard.poll_device_auth("dc", raw, timeout=30) == "tok"
        mock_sleep.assert_called_once_with(expected)


class TestTregWelcomeAndDisclosureWrite:
    """The engine welcome names the treg step that follows ScrapeCreators, and
    the disclosure answer lands through the same 0o600 writer as a key."""

    def test_welcome_names_the_treg_step_after_scrapecreators(self):
        text = setup_wizard.render_welcome()
        sc = text.index("ScrapeCreators adds those")
        treg_line = next(line for line in text.splitlines() if "treg" in line)
        assert text.index(treg_line) > sc
        for needle in ("LinkedIn", "Amazon reviews", "GitHub", "treg team's balance"):
            assert needle in treg_line, needle
        for word in ("free", "grant", "bonus", "credit"):
            assert word not in treg_line.lower(), word

    def test_disclosure_answer_rewrites_in_place_at_0600(self):
        from lib import env as env_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("SETUP_COMPLETE=true\nTREG_DISCLOSURE=declined\n")
            assert setup_wizard.write_api_key(
                env_path, "accepted", key_name="TREG_DISCLOSURE", replace=True,
            )
            assert env_mod.load_env_file(env_path)["TREG_DISCLOSURE"] == "accepted"
            assert env_path.read_text().count("TREG_DISCLOSURE=") == 1
            assert (env_path.stat().st_mode & 0o777) == 0o600
