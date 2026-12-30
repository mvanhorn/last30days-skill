#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
if command -v python3 >/dev/null; then
  python3 -I "$REPO_ROOT/scripts/build_skill.py"
elif command -v python >/dev/null; then
  python -I "$REPO_ROOT/scripts/build_skill.py"
else
  py -3 -I "$REPO_ROOT/scripts/build_skill.py"
fi
