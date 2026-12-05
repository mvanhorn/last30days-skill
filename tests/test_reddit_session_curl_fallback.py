"""Opt-in curl fallback for the logged-in Reddit session transport."""

from __future__ import annotations

from lib import http, reddit_session

COOKIE = "dummy-session-cookie-0123456789abcdef"
URL = "https://www.reddit.com/svc/shreddit/search/?q=curl-fallback&type=posts&t=month&sort=relevance"


class _Stream:
    def __init__(self, data: bytes):
        self.data = data

    def read1(self, size: int) -> bytes:
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


class _Stdin:
    def __init__(self):
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data

    def close(self) -> None:
        return None


class _Proc:
    def __init__(self, stdout: bytes, returncode: int = 0):
        self.stdout = _Stream(stdout)
        self.stdin = _Stdin()
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


class _FakeRequest:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers=None, **kwargs):
        self.calls.append(dict(headers or {}))
        raise http.HTTPError("HTTP 403: Blocked", status_code=403, body="blocked")


def _install(monkeypatch, fake_request, proc):
    popen_calls = []

    def fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        return proc

    monkeypatch.setattr(http, "request", fake_request)
    monkeypatch.setattr(http.shutil, "which", lambda name: "curl" if name == "curl" else None)
    monkeypatch.setattr(http.subprocess, "Popen", fake_popen)
    return popen_calls


def test_403_falls_back_to_curl_and_memoizes(monkeypatch):
    fake_request = _FakeRequest()
    proc = _Proc(("logged-in-page\n200").encode())
    popen_calls = _install(monkeypatch, fake_request, proc)
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")

    first = http.reddit_session_get(URL, f"reddit_session={COOKIE}")
    second = http.reddit_session_get(URL, f"reddit_session={COOKIE}")

    assert first == (200, "logged-in-page", False)
    assert second == (200, "logged-in-page", True)
    assert len(fake_request.calls) == 1
    assert len(popen_calls) == 1
    assert popen_calls[0][1] == "--disable"
    assert f"Cookie: reddit_session={COOKIE}" in proc.stdin.data.decode()


def test_explicitly_disabled_value_keeps_403(monkeypatch):
    fake_request = _FakeRequest()

    def no_curl(*_args, **_kwargs):
        raise AssertionError("curl must not run when the opt-in is not 1")

    monkeypatch.setattr(http, "request", fake_request)
    monkeypatch.setattr(http.subprocess, "Popen", no_curl)
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "0")
    status, body, from_memo = http.reddit_session_get(URL + "&case=off", f"reddit_session={COOKIE}")
    assert (status, body, from_memo) == (403, "blocked", False)


def test_fallback_spends_an_extra_request_budget(monkeypatch):
    fake_request = _FakeRequest()
    _install(monkeypatch, fake_request, _Proc(("logged-in-page\n200").encode()))
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")
    spends = []

    result = http.reddit_session_get(
        URL + "&case=budget", f"reddit_session={COOKIE}",
        on_extra_request=lambda: bool(spends.append(1) or True),
    )

    assert result == (200, "logged-in-page", False)
    assert spends == [1]


def test_fallback_is_skipped_when_extra_budget_is_denied(monkeypatch):
    fake_request = _FakeRequest()
    popen_calls = _install(monkeypatch, fake_request, _Proc(("logged-in-page\n200").encode()))
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")
    result = http.reddit_session_get(
        URL + "&case=denied", f"reddit_session={COOKIE}", on_extra_request=lambda: False,
    )
    assert result == (None, None, False)
    assert popen_calls == []


def test_tiny_deadline_keeps_a_nonzero_curl_timeout(monkeypatch):
    fake_request = _FakeRequest()
    popen_calls = _install(monkeypatch, fake_request, _Proc(("page\n200").encode()))
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")
    # The 10 ms budget is relative to this fixed clock, so a busy runner
    # cannot expire it before the mocked Popen is reached.
    monkeypatch.setattr(http.time, "monotonic", lambda: 0.0)
    http.reddit_session_get(
        URL + "&case=tiny", f"reddit_session={COOKIE}",
        deadline_monotonic=0.01,
    )
    assert popen_calls[0][popen_calls[0].index("--max-time") + 1] == "0.1"


def test_nonzero_curl_exit_keeps_403(monkeypatch):
    fake_request = _FakeRequest()
    _install(monkeypatch, fake_request, _Proc(("partial-page\n200").encode(), returncode=28))
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")
    result = http.reddit_session_get(URL + "&case=exit", f"reddit_session={COOKIE}")
    assert result == (403, "blocked", False)


def test_oversized_curl_response_is_rejected(monkeypatch):
    fake_request = _FakeRequest()
    _install(monkeypatch, fake_request, _Proc(("x" * 200 + "\n200").encode()))
    monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")
    monkeypatch.setattr(http, "MAX_RESPONSE_BYTES", 32)
    result = http.reddit_session_get(URL + "&case=large", f"reddit_session={COOKIE}")
    assert result == (403, "blocked", False)


def test_page_state_accepts_logged_in_class_only():
    page = '<body class="combined-search-page loggedin show-controversial search-page">'
    assert reddit_session.page_state(200, page) == reddit_session.OK
    assert reddit_session.page_state(200, '<body class="theme-beta">') == reddit_session.EXPIRED
    assert reddit_session.page_state(200, "<p>a loggedin result in ordinary text</p>") == reddit_session.EXPIRED
