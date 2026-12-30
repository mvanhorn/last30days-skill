"""Check surviving changelog entries from git diff --raw -z --no-renames."""

import os
import sys
from pathlib import PurePosixPath

from prepare_release import _FRAGMENT_RE


def main() -> None:
    fields = sys.stdin.buffer.read().split(b"\0")
    found = False
    records = iter(fields[:-1])
    for header, raw_path in zip(records, records, strict=True):
        path = PurePosixPath(os.fsdecode(raw_path))
        if path.parent != PurePosixPath("changelog.d") or path.name.startswith(".") or path.name == "README.md":
            continue
        if header.split()[1] not in (b"100644", b"100755") or not _FRAGMENT_RE.search(path.name):
            raise SystemExit(f"Invalid changelog.d fragment: {path.name!r}")
        if path.suffix == ".md":
            found = True
    print(int(found))


if __name__ == "__main__":
    main()
