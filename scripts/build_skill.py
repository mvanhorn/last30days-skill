"""Build dist/last30days.skill from the committed skill tree with Git and Python."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = "dist/last30days.skill"


def build() -> None:
    for args in (["diff", "--quiet"], ["diff", "--cached", "--quiet"]):
        result = subprocess.run(["git", *args], cwd=ROOT)
        if result.returncode == 1:
            sys.exit("error: working tree is dirty; commit or stash before building")
        result.check_returncode()

    target = ROOT / OUTPUT
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".last30days-skill.") as staging:
        archive = Path(staging) / target.name
        # Archiving the skill subtree does not load the repository root's LF rule.
        # Keep Git from applying the contributor's checkout conversion to the ZIP.
        subprocess.run(
            [
                "git", "-c", "core.autocrlf=input", "archive", "--format=zip", "--prefix=last30days/",
                f"--output={archive}", "HEAD:skills/last30days",
                ":(exclude)assets", ":(exclude)agents", ":(exclude).skillignore",
                # Empty TypeScript output with no runtime imports.
                ":(exclude)scripts/lib/vendor/bird-search/lib/twitter-client-types.js",
                ":(exclude)scripts/build-skill.sh", ":(exclude)scripts/compare.sh",
                ":(exclude)scripts/evaluate_search_quality.py",
                ":(exclude)scripts/reddit_canary.py", ":(exclude)scripts/verify_v3.py",
                ":(exclude)scripts/x_lane_parity.py", ":(exclude,glob)scripts/test[-_]*",
            ],
            cwd=ROOT, check=True,
        )
        with zipfile.ZipFile(archive) as bundle:
            files = [entry.filename for entry in bundle.infolist() if not entry.is_dir()]
        count = len(files)
        if count > 200:
            sys.exit(f"error: {count} files in zip, claude.ai's cap is 200")
        manifests = [name for name in files if name.rsplit("/", 1)[-1] == "SKILL.md"]
        if manifests != ["last30days/SKILL.md"]:
            sys.exit("error: expected exactly one SKILL.md at last30days/SKILL.md")

        size = archive.stat().st_size
        if target.is_dir():
            sys.exit(f"error: cannot replace {OUTPUT}: destination is a directory")
        try:
            os.replace(archive, target)
        except OSError as exc:
            sys.exit(f"error: cannot replace {OUTPUT}: {exc.strerror}")

    print(f"built {OUTPUT} ({count} files, {size:,} bytes)")
    print("upload via the claude.ai skill UI")


if __name__ == "__main__":
    try:
        build()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
    except (OSError, zipfile.BadZipFile) as exc:
        sys.exit(f"error: {exc}")
