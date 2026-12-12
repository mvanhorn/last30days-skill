"""Tests for the interpreter-picking launcher that runs the Stop hook (issue #1873)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPO_ROOT / "skills" / "last30days" / "scripts" / "run-python.sh"
HOOKS_JSON = REPO_ROOT / ".claude-plugin" / "hooks.json"
SH = shutil.which("sh")

posix_only = pytest.mark.skipif(
    sys.platform == "win32" or SH is None,
    reason="launcher is exercised with fake POSIX interpreters",
)


def _fake(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


# Stands in for the Microsoft Store placeholder: message on stderr, non-zero exit.
_STORE_STUB = (
    'echo "Python was not found; run without arguments to install from the '
    'Microsoft Store" >&2\nexit 9009\n'
)
# A working interpreter: records its argv and the first stdin line, then exits 0.
_WORKING = (
    '[ "$1" = "-c" ] && exit 0\n'
    'IFS= read -r line\n'
    'printf "%s\\n" "$0" "$@" "$line" > "$FAKE_PYTHON_OUT"\n'
)


def _versioned(version: tuple[int, int, int]) -> str:
    """Fake interpreter: the probe sees `version`; a real run records its argv."""
    shim = f"import sys; sys.version_info = {version + ('final', 0)!r}; exec(sys.argv[1])"
    return (
        f'[ "$1" = "-c" ] && exec "{sys.executable}" -c "{shim}" "$2"\n'
        'IFS= read -r line\n'
        'printf "%s\\n" "$0" "$@" "$line" > "$FAKE_PYTHON_OUT"\n'
    )


def _run(bin_dir: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {"PATH": str(bin_dir), "FAKE_PYTHON_OUT": str(bin_dir / "out.txt")}
    return subprocess.run(
        [SH, str(LAUNCHER), *args],
        input=stdin,
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )


def test_hooks_json_runs_hook_through_launcher():
    doc = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    command = doc["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert command.startswith("sh "), command
    assert "scripts/run-python.sh" in command
    assert "scripts/capture_brief_hook.py" in command
    assert LAUNCHER.is_file()


@posix_only
def test_skips_store_stub_and_uses_python(tmp_path):
    _fake(tmp_path, "python3", _STORE_STUB)
    _fake(tmp_path, "python", _WORKING)
    result = _run(tmp_path, "hook.py", "--flag", stdin='{"x": 1}\n')
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    recorded = (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines()
    assert recorded[1:] == ["hook.py", "--flag", '{"x": 1}']


@posix_only
def test_prefers_python3_when_it_works(tmp_path):
    _fake(tmp_path, "python3", _WORKING)
    _fake(tmp_path, "python", 'echo wrong > "$FAKE_PYTHON_OUT"\n')
    result = _run(tmp_path, "hook.py")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines()[0].endswith("python3")


@posix_only
def test_falls_back_to_py_launcher(tmp_path):
    _fake(tmp_path, "python3", _STORE_STUB)
    _fake(tmp_path, "python", _STORE_STUB)
    _fake(tmp_path, "py", '[ "$1" = "-3" ] || exit 1\nshift\n' + _WORKING)
    result = _run(tmp_path, "hook.py")
    assert result.returncode == 0, result.stderr
    recorded = (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines()
    assert recorded[0].endswith("py")
    assert recorded[1] == "hook.py"


@posix_only
def test_python2_is_not_accepted(tmp_path):
    # `python` on some systems is still Python 2: it must not run the hook.
    _fake(tmp_path, "python", '[ "$1" = "-c" ] && exit 1\necho ran > "$FAKE_PYTHON_OUT"\n')
    result = _run(tmp_path, "hook.py")
    assert result.returncode == 0
    assert not (tmp_path / "out.txt").exists()


@posix_only
def test_silent_success_when_no_interpreter(tmp_path):
    _fake(tmp_path, "python3", _STORE_STUB)
    result = _run(tmp_path, "hook.py")
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


@posix_only
def test_propagates_hook_exit_code(tmp_path):
    _fake(tmp_path, "python3", '[ "$1" = "-c" ] && exit 0\nexit 3\n')
    assert _run(tmp_path, "hook.py").returncode == 3


@posix_only
def test_skips_python_older_than_supported_minimum(tmp_path):
    # `python3` is 3.9 (cannot run `dataclass(slots=True)`), `py -3` is 3.12.
    _fake(tmp_path, "python3", _versioned((3, 9, 6)))
    _fake(tmp_path, "python", _versioned((3, 9, 6)))
    _fake(tmp_path, "py", '[ "$1" = "-3" ] || exit 1\nshift\n' + _versioned((3, 12, 0)))
    result = _run(tmp_path, "hook.py")
    assert result.returncode == 0, result.stderr
    recorded = (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines()
    assert recorded[0].endswith("py")


@posix_only
def test_only_old_python_exits_silently(tmp_path):
    _fake(tmp_path, "python3", _versioned((3, 11, 9)))
    result = _run(tmp_path, "hook.py")
    assert result.returncode == 0
    assert result.stdout == "" and result.stderr == ""
    assert not (tmp_path / "out.txt").exists()
