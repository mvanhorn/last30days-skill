"""The engine badge version can be supplied by a host that vendors the engine."""

from __future__ import annotations

from lib import render


def test_skill_version_prefers_host_supplied_env(monkeypatch):
    monkeypatch.setenv("LAST30DAYS_VERSION", "7.8.9")
    assert render._skill_version() == "7.8.9"


def test_skill_version_ignores_blank_env(monkeypatch):
    monkeypatch.setenv("LAST30DAYS_VERSION", "  ")
    assert render._skill_version() != "  "
