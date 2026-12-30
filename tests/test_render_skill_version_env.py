"""The engine badge version can be supplied by a host that vendors the engine."""

from __future__ import annotations

from lib import render


def _vendored_render(tmp_path, monkeypatch):
    """Point render at a layout with no plugin.json or SKILL.md above it."""
    fake = tmp_path / "vendored" / "lib" / "render.py"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    monkeypatch.setattr(render, "__file__", str(fake))


def test_vendored_layout_uses_host_supplied_version(tmp_path, monkeypatch):
    _vendored_render(tmp_path, monkeypatch)
    monkeypatch.setenv("LAST30DAYS_VERSION", "7.8.9")
    assert render._skill_version() == "7.8.9"


def test_vendored_layout_without_env_is_unknown(tmp_path, monkeypatch):
    _vendored_render(tmp_path, monkeypatch)
    monkeypatch.delenv("LAST30DAYS_VERSION", raising=False)
    assert render._skill_version() == "?"


def test_blank_env_falls_back_to_file_walk(tmp_path, monkeypatch):
    _vendored_render(tmp_path, monkeypatch)
    monkeypatch.setenv("LAST30DAYS_VERSION", "  ")
    assert render._skill_version() == "?"
    skill_root = tmp_path / "vendored"
    (skill_root / "SKILL.md").write_text('---\nname: t\nversion: "3.2.1"\n---\n')
    assert render._skill_version() == "3.2.1"
