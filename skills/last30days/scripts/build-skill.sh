#!/usr/bin/env bash
# Shell entry point for the source-checkout builder. Windows can run it directly
# with py -3 -I scripts/build_skill.py.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
if command -v python3 >/dev/null; then
  python3 -I "$REPO_ROOT/scripts/build_skill.py"
elif command -v python >/dev/null; then
  python -I "$REPO_ROOT/scripts/build_skill.py"
else
  py -3 -I "$REPO_ROOT/scripts/build_skill.py"
fi
