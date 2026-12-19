"""Tests for scripts/lib/health.py and pipeline degradation preservation."""

import subprocess
from unittest import mock

from lib import health, pipeline


class TestProbeDependency:
    def teardown_method(self):
        health.clear_dependency_probe_cache()

    def test_missing_when_not_on_path(self):
        health.clear_dependency_probe_cache()
        result = health.probe_dependency("definitely-not-a-real-binary-xyz")
        assert result.status == health.MISSING
        assert not result.ok

    def test_ok_on_exit_zero(self):
        health.clear_dependency_probe_cache()
        fake = subprocess.CompletedProcess(args=["fake", "--version"], returncode=0, stdout="1.2.3", stderr="")
        with mock.patch.object(health.shutil, "which", return_value="/usr/bin/fake"), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=fake):
            result = health.probe_dependency("fake")
        assert result.status == health.OK
        assert result.ok
        assert result.detail == "1.2.3"

    def test_broken_on_nonzero_exit(self):
        health.clear_dependency_probe_cache()
        fake = subprocess.CompletedProcess(args=["fake", "--version"], returncode=1, stdout="", stderr="boom")
        with mock.patch.object(health.shutil, "which", return_value="/usr/bin/fake"), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=fake):
            result = health.probe_dependency("fake")
        assert result.status == health.BROKEN
        assert not result.ok
        assert "boom" in result.detail

    def test_timeout(self):
        health.clear_dependency_probe_cache()
        with mock.patch.object(health.shutil, "which", return_value="/usr/bin/fake"), \
             mock.patch.object(health.subproc, "run_with_timeout", side_effect=health.subproc.SubprocTimeout("timed out")):
            result = health.probe_dependency("fake", timeout=1.0)
        assert result.status == health.TIMEOUT
        assert "timed out" in result.detail

    def test_broken_when_exec_raises(self):
        health.clear_dependency_probe_cache()
        with mock.patch.object(health.shutil, "which", return_value="/usr/bin/x"), \
             mock.patch.object(health.subproc, "run_with_timeout", side_effect=OSError("exec format error")):
            result = health.probe_dependency("x")
        assert result.status == health.BROKEN
        assert "exec format error" in result.detail

    def test_broken_on_exit_127(self):
        health.clear_dependency_probe_cache()
        fake = subprocess.CompletedProcess(args=["x", "--version"], returncode=127, stdout="", stderr="not found")
        with mock.patch.object(health.shutil, "which", return_value="/usr/bin/x"), \
             mock.patch.object(health.subproc, "run_with_timeout", return_value=fake):
            result = health.probe_dependency("x")
        assert result.status == health.BROKEN
        assert "not found" in result.detail


class _FakeCandidate:
    def __init__(self, sources):
        self.sources = sources


def _candidates(n=6):
    return [_FakeCandidate(["reddit"]) for _ in range(n)]


class TestDegradationWarnings:
    """Partial failures survive as a distinct 'degraded' warning."""

    def test_degraded_surfaced_distinctly_from_failed(self):
        warnings = pipeline._warnings(
            items_by_source={"reddit": [object()], "github": [object()]},
            candidates=_candidates(),
            errors_by_source={"x": "hard failure"},
            degraded_by_source={"reddit": "429 on one subquery"},
        )
        joined = " | ".join(warnings)
        assert "Some sources failed: x" in joined
        assert "degraded" in joined.lower()
        assert "reddit" in joined

    def test_no_degraded_warning_when_none(self):
        warnings = pipeline._warnings(
            items_by_source={"reddit": [object()]},
            candidates=_candidates(),
            errors_by_source={},
            degraded_by_source={},
        )
        assert not any("degraded" in w.lower() for w in warnings)


def test_pinned_installer_string_lives_in_one_place():
    """Setup and doctor share one pinned catalog installer, so a version bump
    cannot leave the two pointing at different releases."""
    import re
    from pathlib import Path

    lib_dir = Path(health.__file__).parent
    pinned = re.compile(r"@mvanhorn/printing-press-library@\d")
    hits = [
        f"{path.name}:{lineno}"
        for path in sorted(lib_dir.glob("*.py"))
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pinned.search(line)
    ]
    assert len(hits) == 1 and hits[0].startswith("health.py:"), hits
