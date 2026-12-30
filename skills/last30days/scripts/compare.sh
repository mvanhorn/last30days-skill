#!/bin/bash

set -e

if [ $# -eq 0 ]; then
  echo "Usage: bash skills/last30days/scripts/compare.sh <topic>"
  echo "  Example: bash skills/last30days/scripts/compare.sh Kevin Rose"
  exit 1
fi
TOPIC="$*"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# The installed public and beta skills can use different filename rules.
SLUGS=$(cd "$SCRIPT_DIR" && PYTHONIOENCODING=utf-8 "${LAST30DAYS_PYTHON:-python3}" -c '
import sys
from lib import library

topic = sys.argv[1]
print(library.filename_slug(library.slugify(topic)), library.topic_filename_slug(topic))
' "$TOPIC")
read -r LEGACY_SLUG CURRENT_SLUG <<< "$SLUGS"
LAST30DAYS_MEMORY_DIR="${LAST30DAYS_MEMORY_DIR:-$HOME/Documents/Last30Days}"
DIR="$LAST30DAYS_MEMORY_DIR"
DATE=$(date +%Y-%m-%d)

list_reports() {
  local suffix=$1 slug prefix path tail
  for slug in "$LEGACY_SLUG" "$CURRENT_SLUG"; do
    prefix="$DIR/$slug-raw$suffix"
    for path in "$prefix"*.md; do
      tail=${path#"$prefix"}
      if [[ -f "$path" && $tail =~ ^(-[0-9]{4}-[0-9]{2}-[0-9]{2}(-[0-9]+)?)?\.md$ ]]; then
        printf '%s\n' "$path"
      fi
    done
  done | LC_ALL=C sort -u
}

run_skill() {
  local skill=$1 suffix=$2 before after saved
  # Each successful save creates a fresh path, including on filename collisions.
  before=$(list_reports "$suffix")
  claude -p "/$skill $TOPIC" > /dev/null 2>&1 || {
    printf '  /%s exited with status %s\n' "$skill" "$?" >&2
    return 1
  }
  after=$(list_reports "$suffix")
  saved=$(LC_ALL=C comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after"))
  [[ -n "$saved" && "$saved" != *$'\n'* ]] || return 1
  printf '%s\n' "$saved"
}

echo "=============================================="
echo " A/B Test: $TOPIC"
echo " Date: $DATE"
echo "=============================================="
echo ""

echo "[1/2] Running /last30days (public release)..."
echo "  This takes 2-4 minutes..."
if RELEASE_FILE=$(run_skill last30days ""); then
  echo "  Done: $RELEASE_FILE"
else
  echo "  FAILED: no confirmed new raw Markdown report"
fi
echo ""

echo "  Waiting 30s for API rate limits..."
sleep 30

echo "[2/2] Running /last30days-beta (private beta)..."
echo "  This takes 2-4 minutes..."
if BETA_FILE=$(run_skill last30days-beta -beta); then
  echo "  Done: $BETA_FILE"
else
  echo "  FAILED: no confirmed new raw Markdown report"
fi
echo ""

if [[ -z "$RELEASE_FILE" || -z "$BETA_FILE" ]]; then
  exit 1
fi

echo "=============================================="
echo " Both complete. Raw files:"
echo "=============================================="
echo ""
ls -la -- "$RELEASE_FILE" "$BETA_FILE"
echo ""
echo "To compare, run in Claude Code:"
echo "  Read and compare these raw research files, produce a detailed report:"
echo "  $RELEASE_FILE"
echo "  $BETA_FILE"
echo ""
echo "Beta output should start with a line like:"
echo "  🧪 last30days-beta · branch <name> · synced $DATE"
echo "If that line is missing, the beta badge regressed. See docs/plans/2026-04-17-005-*-plan.md."
echo ""
