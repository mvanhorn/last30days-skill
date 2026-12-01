"""Opt-in curl fallback for the logged-in Reddit session transport."""

from __future__ import annotations

from lib import http, reddit_session

COOKIE = "dummy-session-cookie-0123456789abcdef"
URL = "https://www.reddit.com/svc/shreddit/search/?q=curl-fallback&type=posts&t=month&sort=relevance"


class _Proc:
    def __init__(self, stdout: bytes):
        self.stdout = stdout


def test_403_falls_back_to_curl_when_enabled(monkeypatch):
    seen = []

    def fake_request(method, url, headers=None, **kwargs):
        seen.append(dict(headers or {}))
        raise http.HTTPError("HTTP 403: Blocked", status_code=403, body="blocked")

    def fake_run(cmd, **kwargs):
        assert cmd[0] == "curl"
        assert "--config" in cmd
        assert f"Cookie: reddit_session={COOKIE}" in kwargs["input"].decode()
        assert "--max-redirs" in cmd
        return _Proc(("logged-in-page\n200").encode())

    monkeypatch.setattr(http, "request", fake_request)
    monkeypatch.setattr(http.shutil, "which", lambda name: "curl" if name == "curl" else None)
    monkeypatch.setattr(http.subprocess, "run", fake_run)
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")

    status, body, from_memo = http.reddit_session_get(URL, f"reddit_session={COOKIE}")

    assert (status, body, from_memo) == (200, "logged-in-page", False)
    assert seen[0]["Cookie"] == f"reddit_session={COOKIE}"


def test_403_without_opt_in_stays_a_403(monkeypatch):
    def fake_request(method, url, headers=None, **kwargs):
        raise http.HTTPError("HTTP 403: Blocked", status_code=403, body="blocked")

    monkeypatch.setattr(http, "request", fake_request)
    monkeypatch.setattr(http.subprocess, "run", lambda *_a, **_k: pytest_fail())

    def pytest_fail():
        raise AssertionError("curl must not run without the opt-in")

    monkeypatch.delenv(http.REDDIT_CURL_FALLBACK_VAR, raising=False)
    status, body, from_memo = http.reddit_session_get(URL + "&case=off", f"reddit_session={COOKIE}")
    assert (status, body, from_memo) == (403, "blocked", False)


def test_page_state_accepts_old_reddit_logged_in_class():
    page = '<body class="combined-search-page loggedin show-controversial search-page">'
    assert reddit_session.page_state(200, page) == reddit_session.OK
    assert reddit_session.page_state(200, '<body class="theme-beta">') == reddit_session.EXPIRED
