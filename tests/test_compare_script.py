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


@pytest.fixture
def compare(tmp_path):
    bash = shutil.which("bash")
    if os.name == "nt" or bash is None:
        pytest.skip("needs a POSIX shell with executable stubs")

    stubs = tmp_path / "bin"
    stubs.mkdir()
    claude = stubs / "claude"
    claude.write_text(
        """#!/bin/sh
case "$2" in
  "/last30days "*)
    output=$PUBLIC_REPORT
    status=$PUBLIC_STATUS
    if [ -n "$UNRELATED_REPORT" ]; then
      printf 'other topic\n' > "$UNRELATED_REPORT"
    fi
    ;;
  "/last30days-beta "*) output=$BETA_REPORT; status=$BETA_STATUS ;;
  *) exit 2 ;;
esac
if [ -n "$output" ]; then
  printf 'report\n' > "$output"
fi
exit "$status"
""",
        encoding="utf-8",
    )
    sleep = stubs / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    claude.chmod(0o755)
    sleep.chmod(0o755)

    def run(topic, public=None, beta=None, *, unrelated=None, public_status=0, beta_status=0):
        return subprocess.run(
            [bash, str(SCRIPTS / "compare.sh"), topic.strip()],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            env={
                **os.environ,
                "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
                "LAST30DAYS_MEMORY_DIR": str(tmp_path),
                "LAST30DAYS_PYTHON": sys.executable,
                "PUBLIC_REPORT": str(public) if public else "",
                "BETA_REPORT": str(beta) if beta else "",
                "UNRELATED_REPORT": str(unrelated) if unrelated else "",
                "PUBLIC_STATUS": str(public_status),
                "BETA_STATUS": str(beta_status),
            },
        )

    return run


@pytest.mark.parametrize(
    "topic", ["Kevin Rose", "Маркетинг в Telegram", "multi model comparison " * 25]
)
def test_compare_finds_saved_reports(tmp_path, compare, topic):
    slug = library.topic_filename_slug(topic.strip())
    saved = [tmp_path / f"{slug}-raw.md", tmp_path / f"{slug}-raw-beta.md"]
    result = compare(topic, *saved)
    assert result.returncode == 0, result.stderr
    assert "FAILED" not in result.stdout
    for path in saved:
        assert f"Done: {path}" in result.stdout


@pytest.mark.parametrize("legacy_side", ["public", "beta"])
def test_compare_finds_mixed_version_reports_with_existing_files(tmp_path, compare, legacy_side):
    topic = "Маркетинг в Telegram"
    legacy = library.filename_slug(library.slugify(topic))
    current = library.topic_filename_slug(topic)
    public_slug = legacy if legacy_side == "public" else current
    beta_slug = legacy if legacy_side == "beta" else current
    stale = [tmp_path / f"{public_slug}-raw.md", tmp_path / f"{beta_slug}-raw-beta.md"]
    for path in stale:
        path.write_text("earlier report", encoding="utf-8")
    saved = [
        tmp_path / f"{public_slug}-raw-2026-12-30.md",
        tmp_path / f"{beta_slug}-raw-beta-2026-12-30-2.md",
    ]

    result = compare(topic, *saved)

    assert result.returncode == 0, result.stdout
    for path in saved:
        assert f"Done: {path}\n" in result.stdout
    for path in stale:
        assert f"Done: {path}\n" not in result.stdout


def test_compare_reports_missing_new_output_even_with_existing_reports(tmp_path, compare):
    for filename in ("kevin-rose-raw.md", "kevin-rose-raw-beta.md"):
        (tmp_path / filename).write_text("earlier report", encoding="utf-8")

    result = compare("Kevin Rose")

    assert result.returncode == 1
    assert "FAILED" in result.stdout
    assert "Done:" not in result.stdout


@pytest.mark.parametrize("public_saves", [True, False])
def test_compare_ignores_a_concurrent_report_for_another_topic(tmp_path, compare, public_saves):
    public = tmp_path / "kevin-rose-raw.md"
    beta = tmp_path / "kevin-rose-raw-beta.md"
    unrelated = tmp_path / "video-platforms-raw-2026-12-30.md"

    result = compare("Kevin Rose", public if public_saves else None, beta, unrelated=unrelated)

    assert unrelated.read_text(encoding="utf-8") == "other topic\n"
    assert str(unrelated) not in result.stdout
    if public_saves:
        assert result.returncode == 0, result.stdout
        assert f"Done: {public}\n" in result.stdout
        assert f"Done: {beta}\n" in result.stdout
    else:
        assert result.returncode == 1
        assert "FAILED" in result.stdout
        assert "To compare" not in result.stdout


@pytest.mark.parametrize("failed_side", ["public", "beta"])
def test_compare_rejects_report_from_failed_command(tmp_path, compare, failed_side):
    public = tmp_path / "kevin-rose-raw.md"
    beta = tmp_path / "kevin-rose-raw-beta.md"
    failed = public if failed_side == "public" else beta
    result = compare(
        "Kevin Rose", public, beta,
        public_status=7 if failed_side == "public" else 0,
        beta_status=7 if failed_side == "beta" else 0,
    )

    assert failed.is_file()
    assert result.returncode == 1
    assert "FAILED" in result.stdout
    assert f"Done: {failed}\n" not in result.stdout
    assert "To compare" not in result.stdout
