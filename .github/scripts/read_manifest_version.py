#!/usr/bin/env python3
"""Print the lockstep version string from a manifest file on stdin.

Used by .github/workflows/changelog-guard.yml and prepare-release.yml so
version parsing and the lockstep file list stay in one place (and outside
YAML ``run: |`` blocks, where column-0 Python breaks Actions).

Usage:
  git show REF:path | python3 .github/scripts/read_manifest_version.py path
  python3 .github/scripts/read_manifest_version.py --list-paths
"""

from __future__ import annotations

import json
import re
import sys

LOCKSTEP_PATHS: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    "skills/last30days/SKILL.md",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    ".codex-plugin/plugin.json",
    ".grok-plugin/plugin.json",
    ".grok-plugin/marketplace.json",
    "gemini-extension.json",
    "mcp/manifest.json",
)


def version_from(path: str, text: str) -> str:
    if path.endswith("pyproject.toml"):
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', text)
        return match.group(1) if match else ""
    if path.endswith("SKILL.md"):
        match = re.search(r'(?m)^version:\s*"([^"]+)"\s*$', text)
        return match.group(1) if match else ""
    if path.endswith("uv.lock"):
        match = re.search(
            r'(?ms)^\[\[package\]\]\nname = "last30days-skill"\nversion = "([^"]+)"',
            text,
        )
        return match.group(1) if match else ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid JSON in {path}: {exc}") from exc
    if path.endswith("marketplace.json"):
        plugins = data.get("plugins") or []
        return plugins[0].get("version", "") if plugins else ""
    return data.get("version", "") or ""


def main(argv: list[str]) -> int:
    if argv[1:] == ["--list-paths"]:
        sys.stdout.write("\n".join(LOCKSTEP_PATHS) + "\n")
        return 0
    if len(argv) != 2:
        print(
            "usage: read_manifest_version.py PATH < manifest | --list-paths",
            file=sys.stderr,
        )
        return 2
    path = argv[1]
    text = sys.stdin.read()
    sys.stdout.write(version_from(path, text))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
