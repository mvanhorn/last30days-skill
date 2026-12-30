#!/bin/bash

set -e

if [ $# -eq 0 ]; then
  echo "Usage: bash skills/last30days/scripts/compare.sh <topic>"
  echo "  Example: bash skills/last30days/scripts/compare.sh Kevin Rose"
  exit 1
fi
TOPIC="$*"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Ask the engine for the filename slug so both always agree on the saved path.
SLUG=$(cd "$SCRIPT_DIR" && PYTHONIOENCODING=utf-8 "${LAST30DAYS_PYTHON:-python3}" -c \
  'import sys; from lib import library; sys.stdout.write(library.topic_filename_slug(sys.argv[1]))' "$TOPIC")
LAST30DAYS_MEMORY_DIR="${LAST30DAYS_MEMORY_DIR:-$HOME/Documents/Last30Days}"
DIR="$LAST30DAYS_MEMORY_DIR"
DATE=$(date +%Y-%m-%d)

echo "=============================================="
echo " A/B Test: $TOPIC"
echo " Date: $DATE"
echo "=============================================="
echo ""

echo "[1/2] Running /last30days (public release)..."
echo "  This takes 2-4 minutes..."
claude -p "/last30days $TOPIC" > /dev/null 2>&1 || true
RELEASE_FILE="$DIR/${SLUG}-raw.md"
[ -f "$RELEASE_FILE" ] && echo "  Done: $RELEASE_FILE" || echo "  FAILED: no output file"
echo ""

echo "  Waiting 30s for API rate limits..."
sleep 30

echo "[2/2] Running /last30days-beta (private beta)..."
echo "  This takes 2-4 minutes..."
claude -p "/last30days-beta $TOPIC" > /dev/null 2>&1 || true
BETA_FILE="$DIR/${SLUG}-raw-beta.md"
[ -f "$BETA_FILE" ] && echo "  Done: $BETA_FILE" || echo "  FAILED: no output file"
echo ""

echo "=============================================="
echo " Both complete. Raw files:"
echo "=============================================="
echo ""
ls -la "$DIR/${SLUG}-raw"*.md 2>/dev/null || echo "  (no files found - check if skills saved correctly)"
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
