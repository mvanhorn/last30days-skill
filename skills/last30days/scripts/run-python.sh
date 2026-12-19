#!/bin/sh
# Run a Python script with the first working Python 3.12+ interpreter.
#
# Usage: sh run-python.sh <script.py> [args...]
#
# Hard-coding `python3` breaks the Stop hook on Windows: python.org installs
# provide `python` and `py`, while `python3` is only the Microsoft Store
# placeholder, which fails before the script can read LAST30DAYS_AUTO_CAPTURE.
# Each candidate is probed and skipped unless it is Python 3.12+ (the supported
# minimum, see MIN_PYTHON in last30days.py), so the placeholder, a Python 2
# `python` or an older Python 3 is never picked.
#
# The hook is silent by design: with no usable interpreter this exits 0 without
# output instead of surfacing a hook failure after every turn.

PROBE='import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'

# Probe with stdin closed so the hook payload is left for the real run.
if python3 -c "$PROBE" </dev/null >/dev/null 2>&1; then
  exec python3 "$@"
elif python -c "$PROBE" </dev/null >/dev/null 2>&1; then
  exec python "$@"
elif py -3 -c "$PROBE" </dev/null >/dev/null 2>&1; then
  exec py -3 "$@"
fi
exit 0
