# ruff: noqa: E402
"""Tests for --days / --lookback-days window validation."""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "skills" / "last30days" / "scripts"))

import last30days as cli
from lib import discovery_handoff


class LookbackDaysValidationTests(unittest.TestCase):
    def setUp(self):
        self.parser = cli.build_parser()

    def _parse(self, *argv):
        return self.parser.parse_known_args([*argv, "ai news"])

    def test_accepts_window_bounds(self):
        for value in ("0", "30", "3650"):
            args, extra = self._parse("--days", value)
            self.assertEqual(int(value), args.lookback_days)
            self.assertEqual([], extra)

    def test_accepts_lookback_days_alias(self):
        args, _ = self._parse("--lookback-days", "7")
        self.assertEqual(7, args.lookback_days)

    def test_rejects_negative_window(self):
        # A negative window reaches dates.get_date_range as-is, where from_date
        # lands after to_date: every dated item is filtered out and the run
        # reports "complete" with an empty window instead of failing.
        for value in ("-1", "-5"):
            with self.assertRaises(SystemExit) as ctx:
                self._parse("--days", value)
            self.assertEqual(2, ctx.exception.code)

    def test_rejects_window_that_overflows_date_arithmetic(self):
        # These parsed fine and then escaped as an unhandled OverflowError
        # ("date value out of range") from dates.get_date_range.
        for value in (str(discovery_handoff.MAX_LOOKBACK_DAYS + 1), "999999999"):
            with self.assertRaises(SystemExit) as ctx:
                self._parse("--days", value)
            self.assertEqual(2, ctx.exception.code)

    def test_rejects_non_integer(self):
        with self.assertRaises(SystemExit) as ctx:
            self._parse("--days", "abc")
        self.assertEqual(2, ctx.exception.code)


if __name__ == "__main__":
    unittest.main()
