"""An unsuccessful --output replacement leaves the existing report intact."""

from contextlib import contextmanager

import pytest

import last30days as cli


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
