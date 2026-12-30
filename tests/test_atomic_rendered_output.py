"""An unsuccessful --output replacement leaves the existing report intact."""

import errno
import os
import struct
import subprocess
import sys
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

import last30days as cli
from lib import private_files


def test_explicit_output_keeps_previous_report_on_mid_write(tmp_path, monkeypatch):
    destination = tmp_path / "report.json"
    destination.write_text('{"previous": true}', encoding="utf-8")
    fdopen = cli.os.fdopen

    class IncompleteWrite:
        def __init__(self, handle):
            self.handle = handle

        def write(self, content):
            self.handle.write(content[:5])
            self.handle.flush()
            raise OSError("simulated full filesystem")

    @contextmanager
    def fail_mid_write(fd, *args, **kwargs):
        with fdopen(fd, *args, **kwargs) as handle:
            yield IncompleteWrite(handle)

    monkeypatch.setattr(cli.os, "fdopen", fail_mid_write)
    with pytest.raises(OSError, match="simulated full filesystem"):
        cli.save_rendered_output('{"replacement":true}', str(destination))

    assert destination.read_text(encoding="utf-8") == '{"previous": true}'
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.skipif(cli.os.name != "posix", reason="POSIX filename limits")
def test_explicit_output_replaces_long_filename(tmp_path):
    destination = tmp_path / ("a" * 250 + ".json")
    destination.write_text("old", encoding="utf-8")

    cli.save_rendered_output("new", str(destination))

    assert destination.read_text(encoding="utf-8") == "new"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.skipif(cli.os.name != "posix", reason="POSIX file modes")
@pytest.mark.parametrize("private, expected_mode", [(False, 0o640), (True, 0o600)])
def test_explicit_output_replaces_content_at_expected_mode(tmp_path, private, expected_mode):
    destination = tmp_path / "report.json"
    destination.write_text('{"previous": true}', encoding="utf-8")
    destination.chmod(0o640)

    assert cli.save_rendered_output("{}", str(destination), private=private) == destination.resolve()

    assert destination.read_text(encoding="utf-8") == "{}"
    assert destination.stat().st_mode & 0o777 == expected_mode


@pytest.mark.skipif(cli.os.name != "posix", reason="POSIX file modes")
def test_explicit_output_respects_read_only_file(tmp_path):
    destination = tmp_path / "report.md"
    destination.write_text("old", encoding="utf-8")
    destination.chmod(0o444)
    if cli.os.access(destination, cli.os.W_OK):
        pytest.skip("Current user can write read-only files")

    with pytest.raises(PermissionError):
        cli.save_rendered_output("new", str(destination))
    assert destination.read_text(encoding="utf-8") == "old"


@pytest.mark.skipif(os.name != "posix", reason="POSIX groups")
def test_shared_report_keeps_its_group(tmp_path):
    report = tmp_path / "report.md"
    report.write_text("old")
    group = next((g for g in os.getgroups() if g != report.stat().st_gid), None)
    if group is None:
        pytest.skip("No second group available")
    os.chown(report, -1, group)
    report.chmod(0o640)

    cli.save_rendered_output("new", str(report))

    assert report.read_text() == "new"
    assert report.stat().st_gid == group
    assert report.stat().st_mode & 0o777 == 0o640


def test_access_copy_failure_preserves_previous_report(tmp_path, monkeypatch):
    report = tmp_path / "report.md"
    report.write_text("old")
    monkeypatch.setattr(cli, "preserve_report_access", Mock(side_effect=PermissionError("denied")))

    with pytest.raises(PermissionError, match="denied"):
        cli.save_rendered_output("new", str(report))
    assert report.read_text() == "old"
    assert list(tmp_path.iterdir()) == [report]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ACLs")
def test_shared_report_keeps_macos_acl(tmp_path):
    report = tmp_path / "report.md"
    report.write_text("old")
    report.chmod(0o600)
    subprocess.run(["chmod", "+a", "group:everyone allow read", report], check=True)

    cli.save_rendered_output("new", str(report))

    assert report.read_text() == "new"
    assert "group:everyone allow read" in subprocess.check_output(["ls", "-le", report], text=True)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux POSIX ACLs")
@pytest.mark.parametrize("private", [False, True])
def test_report_access_acl(tmp_path, private):
    report = tmp_path / "report.md"
    report.write_text("old")
    # Linux posix_acl_xattr v2: owner, named reader, group, mask, other.
    entries = [(1, 6, -1), (2, 4, 12345), (4, 0, -1), (16, 4, -1), (32, 0, -1)]
    acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHi", *e) for e in entries)
    key = "system.posix_acl_access"
    try:
        os.setxattr(report, key, acl)
    except OSError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("Filesystem has no POSIX ACL support")
        raise

    cli.save_rendered_output("new", str(report), private=private)

    assert report.read_text() == "new"
    if private:
        assert key not in os.listxattr(report)
        assert report.stat().st_mode & 0o777 == 0o600
    else:
        assert os.getxattr(report, key) == acl


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DACLs")
def test_shared_report_keeps_windows_acl(tmp_path):
    report = tmp_path / "report.md"
    report.write_text("old")
    subprocess.run(["icacls", report, "/grant", "*S-1-1-0:R"], check=True)
    before = subprocess.check_output(["icacls", report])
    cli.save_rendered_output("new", str(report))
    assert report.read_text() == "new"
    assert subprocess.check_output(["icacls", report]) == before


@pytest.mark.skipif(cli.os.name != "posix", reason="POSIX device file")
def test_private_output_to_devnull_leaves_device_alone(monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("must not chmod or replace a device")

    monkeypatch.setattr(cli.Path, "chmod", forbid)
    monkeypatch.setattr(cli.os, "replace", forbid)
    cli.save_rendered_output("discard", cli.os.devnull, private=True)


@pytest.mark.parametrize("failures", [1, 4])
def test_output_retries_windows_sharing_violation(tmp_path, monkeypatch, failures):
    destination = tmp_path / "report.md"
    destination.write_text("old", encoding="utf-8")
    attempts = 0

    def replace(source, target):
        nonlocal attempts
        attempts += 1
        if attempts <= failures:
            error = PermissionError("file busy")
            error.winerror = 32
            raise error
        cli.os.replace(source, target)

    windows = Mock(wraps=os)
    windows.name = "nt"
    windows.replace = replace
    monkeypatch.setattr(private_files, "os", windows)
    if failures == 1:
        cli.save_rendered_output("new", str(destination))
        assert destination.read_text(encoding="utf-8") == "new"
        assert attempts == 2
    else:
        with pytest.raises(PermissionError, match="file busy"):
            cli.save_rendered_output("new", str(destination))
        assert destination.read_text(encoding="utf-8") == "old"
        assert attempts == 4
    assert list(tmp_path.iterdir()) == [destination]
