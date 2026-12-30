"""Reject impossible research windows before starting any source retrieval."""

import sys

import pytest

import last30days as cli


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--days=-1"], "Lookback days must be non-negative"),
        (["--lookback-days=1000000000"], "lookback window starts before 0001-01-01"),
        (["--as-of=0001-01-02", "--days=30"], "lookback window starts before 0001-01-01"),
    ],
)
def test_invalid_research_window_is_a_cli_error(monkeypatch, capsys, flags, message):
    monkeypatch.setattr(sys, "argv", ["last30days.py", "SQLite", "--mock", "--emit=json", *flags])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert message in capsys.readouterr().err
