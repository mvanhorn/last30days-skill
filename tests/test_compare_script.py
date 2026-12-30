"""compare.sh must look for the same filenames the engine saves."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "last30days" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import library  # noqa: E402


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell with executable stubs")
@pytest.mark.parametrize(
    "topic", ["Kevin Rose", "Маркетинг в Telegram", "multi model comparison " * 25]
)
def test_compare_finds_saved_reports(tmp_path, topic):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is unavailable")
    topic = topic.strip()
    slug = library.topic_filename_slug(topic)
    saved = [tmp_path / f"{slug}-raw.md", tmp_path / f"{slug}-raw-beta.md"]
    for path in saved:
        path.write_text("report", encoding="utf-8")

    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("claude", "sleep"):
        stub = stubs / name
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)

    result = subprocess.run(
        [bash, str(SCRIPTS / "compare.sh"), *topic.split()],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        env={
            **os.environ,
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
            "LAST30DAYS_MEMORY_DIR": str(tmp_path),
            "LAST30DAYS_PYTHON": sys.executable,
        },
    )

    assert result.returncode == 0, result.stderr
    assert "FAILED" not in result.stdout
    for path in saved:
        assert f"Done: {path}" in result.stdout
