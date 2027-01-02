"""Regression tests for P0-1, P1-1, P1-2, P1-3, P1-4, and P1-7 security & reliability fixes."""

from __future__ import annotations

import http.client as stdlib_http_client
import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from lib import (
    bird_x,
    chrome_cdp,
    cookie_extract,
    dedupe,
    env,
    fusion,
    health,
    http,
    perplexity,
    polymarket,
    schema,
    stocktwits,
    trendshift,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BIRD_CLIENT_BASE = (
    REPO_ROOT
    / "skills"
    / "last30days"
    / "scripts"
    / "lib"
    / "vendor"
    / "bird-search"
    / "lib"
    / "twitter-client-base.js"
)


# ---------------------------------------------------------------------------
# P0-1: Reddit session cookie validation, curl escaping, deadline & reaping
# ---------------------------------------------------------------------------


class TestP01RedditSessionCookieAndCurlHardening:
    @pytest.mark.parametrize(
        "bad_value",
        [
            r"abc\r\nX-Injected: yes",
            "abc\r\nX-Injected: yes",
            "abc\nX-Injected: yes",
            "abc\x00def",
            'abc" --output /tmp/pwned',
            "abc; other=1",
            "abc,def",
            "abc def",
            "abc\x7fdef",
            "abc\u00e9def",
        ],
    )
    def test_read_reddit_session_cookie_rejects_malformed_cookie_extract_values(
        self, monkeypatch, bad_value,
    ):
        monkeypatch.setattr(
            cookie_extract,
            "extract_cookies",
            lambda browser, domain, names: {"token_v2": bad_value},
        )
        header, status = env.read_reddit_session_cookie({}, browser="firefox")
        assert header is None
        assert status == "invalid-cookie"

    @pytest.mark.parametrize(
        "cdp_login",
        [
            ("token_v2", "abc\r\nX-Injected: yes"),
            ("token_v2", "abc\x00def"),
            ("token_v2", ""),
            ("evil_name", "valid_token_value"),
        ],
    )
    def test_read_reddit_session_cookie_validates_edge_cdp_source(
        self, monkeypatch, cdp_login,
    ):
        monkeypatch.setattr(env.os, "name", "posix")
        monkeypatch.setattr(cookie_extract, "extract_cookies", lambda *a, **kw: {})
        monkeypatch.setattr(chrome_cdp, "read_reddit_cookie", lambda cfg: cdp_login)
        header, status = env.read_reddit_session_cookie({}, browser="edge")
        assert header is None
        assert status == "invalid-cookie"

    @pytest.mark.skipif(shutil.which("curl") is None, reason="curl binary not installed")
    @pytest.mark.parametrize(
        "poisoned",
        [
            r"abc\r\nX-Injected: pwned",
            'abc" --trace-ascii /tmp/should-not-exist',
        ],
    )
    def test_reddit_curl_fallback_prevents_crlf_and_quote_injection(self, poisoned):
        assert not stdlib_http_client._is_illegal_header_value(
            f"token_v2={poisoned}".encode("latin-1")
        )

        captured = bytearray()
        ready = threading.Event()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def serve() -> None:
            ready.set()
            conn, _ = srv.accept()
            try:
                conn.settimeout(3.0)
                while b"\r\n\r\n" not in captured:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    captured.extend(chunk)
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
                )
            finally:
                conn.close()
                srv.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        ready.wait(timeout=2.0)

        status, body = http._reddit_session_get_curl(
            f"http://127.0.0.1:{port}/test",
            {"Cookie": f"token_v2={poisoned}"},
            timeout=5.0,
            deadline_monotonic=None,
        )
        thread.join(timeout=3.0)

        assert status == 200
        assert body == "ok"
        wire = captured.decode("latin-1", errors="replace")
        assert "\r\nX-Injected:" not in wire
        assert f"\r\nCookie: token_v2={poisoned}\r\n" in wire

    @pytest.mark.parametrize(
        "headers",
        [
            {"Cookie": "token_v2=abc\r\nX-Injected: pwned"},
            {"Cookie": "token_v2=abc\nX-Injected: pwned"},
            {"Cookie": "token_v2=abc\x00def"},
            {"Bad\nName": "value"},
            {"Bad:Name": "value"},
        ],
    )
    def test_reddit_curl_fallback_rejects_control_chars_before_spawning(
        self, monkeypatch, headers,
    ):
        monkeypatch.setattr(http.shutil, "which", lambda name: "/usr/bin/curl")
        popen_mock = mock.Mock(side_effect=AssertionError("curl must not be spawned"))
        monkeypatch.setattr(http.subprocess, "Popen", popen_mock)

        assert http._reddit_session_get_curl(
            "https://www.reddit.com/", headers, timeout=5.0, deadline_monotonic=None,
        ) == (None, None)
        popen_mock.assert_not_called()

    def test_reddit_curl_fallback_waits_after_killing_on_exception(self, monkeypatch):
        class FailingProc:
            def __init__(self) -> None:
                self.killed = False
                self.waited = False
                self.returncode = None
                self.stdin = mock.Mock()
                self.stdin.write.side_effect = BrokenPipeError("broken pipe")
                self.stdout = mock.Mock()

            def poll(self):
                return self.returncode

            def kill(self) -> None:
                self.killed = True

            def wait(self, timeout=None) -> int:
                self.waited = True
                self.returncode = -9
                return -9

        proc = FailingProc()
        monkeypatch.setattr(http.shutil, "which", lambda name: "/usr/bin/curl")
        monkeypatch.setattr(http.subprocess, "Popen", lambda *a, **kw: proc)

        result = http._reddit_session_get_curl(
            "https://www.reddit.com/",
            {"Cookie": "token_v2=valid-cookie"},
            timeout=5.0,
            deadline_monotonic=None,
        )
        assert result == (None, None)
        assert proc.killed is True
        assert proc.waited is True

    def test_reddit_session_get_honors_deadline_during_limiter_acquire(self, monkeypatch):
        limiter = http.RateLimiter(rate_per_sec=0.01, burst=1)
        limiter.acquire()  # Drain the single burst token.
        req_mock = mock.Mock(side_effect=AssertionError("request must not run past deadline"))
        monkeypatch.setattr(http, "request", req_mock)

        started = time.monotonic()
        result = http.reddit_session_get(
            "https://www.reddit.com/r/python/?case=deadline-initial",
            "token_v2=valid-cookie",
            deadline_monotonic=started + 0.05,
            limiter=limiter,
        )
        assert result == (None, None, False)
        assert time.monotonic() - started < 1.0
        req_mock.assert_not_called()

    def test_reddit_session_get_honors_deadline_before_curl_fallback_limiter(
        self, monkeypatch,
    ):
        limiter = http.RateLimiter(rate_per_sec=0.01, burst=1)
        monkeypatch.setenv(http.REDDIT_CURL_FALLBACK_VAR, "1")
        monkeypatch.setattr(
            http,
            "request",
            mock.Mock(side_effect=http.HTTPError("HTTP 403: Blocked", status_code=403, body="blocked")),
        )
        curl_mock = mock.Mock(side_effect=AssertionError("curl must not run past deadline"))
        monkeypatch.setattr(http, "_reddit_session_get_curl", curl_mock)

        started = time.monotonic()
        result = http.reddit_session_get(
            "https://www.reddit.com/r/python/?case=deadline-fallback",
            "token_v2=valid-cookie",
            deadline_monotonic=started + 0.05,
            limiter=limiter,
        )
        assert result == (None, None, False)
        assert time.monotonic() - started < 1.0
        curl_mock.assert_not_called()

    @pytest.mark.parametrize("bad_cookie", ["token_v2=abc\r\nX: y", "token_v2=abc\x00def"])
    def test_reddit_session_get_rejects_control_chars_in_cookie_header(
        self, monkeypatch, bad_cookie,
    ):
        req_mock = mock.Mock(side_effect=AssertionError("request must not run"))
        monkeypatch.setattr(http, "request", req_mock)
        assert http.reddit_session_get(
            "https://www.reddit.com/r/python/?case=bad-cookie",
            bad_cookie,
        ) == (None, None, False)
        req_mock.assert_not_called()


# ---------------------------------------------------------------------------
# P1-1: Vendored Bird X client cross-origin redirect header protection
# ---------------------------------------------------------------------------


class TestP11BirdCrossOriginRedirectHeaders:
    @pytest.mark.skipif(shutil.which("node") is None, reason="node binary not installed")
    def test_bird_twitter_client_base_blocks_cross_origin_csrf_and_auth_type_leak(self):
        script = f"""
import http from 'node:http';
import {{ TwitterClientBase }} from {json.dumps(BIRD_CLIENT_BASE.resolve().as_uri())};

const leaked = [];
const target = http.createServer((req, res) => {{
  leaked.push({{ ...req.headers }});
  res.writeHead(200, {{ 'content-type': 'text/plain' }});
  res.end('ok');
}});
await new Promise((r) => target.listen(0, '127.0.0.1', r));
const targetPort = target.address().port;

const origin = http.createServer((req, res) => {{
  res.writeHead(302, {{ location: `http://127.0.0.1:${{targetPort}}/collect` }});
  res.end();
}});
await new Promise((r) => origin.listen(0, '127.0.0.1', r));
const originPort = origin.address().port;

try {{
  const client = new TwitterClientBase({{
    cookies: {{
      authToken: 'secret_auth_tok_123456',
      ct0: 'secret_ct0_value_123456',
      cookieHeader: 'auth_token=secret_auth_tok_123456; ct0=secret_ct0_value_123456',
    }},
    timeoutMs: 5000,
  }});
  const textRes = await client.fetchTextWithTimeout(`http://127.0.0.1:${{originPort}}/api`, {{
    method: 'GET',
    redirect: 'follow',
    headers: client.getBaseHeaders(),
  }});
  const rawRes = await client.fetchWithTimeout(`http://127.0.0.1:${{originPort}}/api2`, {{
    method: 'GET',
    redirect: 'follow',
    headers: client.getBaseHeaders(),
  }});
  await rawRes.body?.cancel().catch(() => {{}});
  console.log(JSON.stringify({{
    leaked,
    textStatus: textRes.status,
    textOk: textRes.ok,
    rawStatus: rawRes.status,
    rawOk: rawRes.ok,
  }}));
}} finally {{
  origin.close();
  target.close();
}}
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        assert data["leaked"] == []
        assert data["textStatus"] == 302
        assert data["textOk"] is False
        assert data["rawStatus"] == 302
        assert data["rawOk"] is False


# ---------------------------------------------------------------------------
# P1-2: URL path traversal guards (Perplexity, Polymarket, StockTwits)
# ---------------------------------------------------------------------------


class TestP12UrlPathTraversalGuards:
    @pytest.mark.parametrize(
        "bad_id",
        [
            "../v1/account/keys?debug=1",
            "..",
            ".",
            "resp/../../keys",
            "resp?extra=1",
            "resp#frag",
            "resp%2f1",
            "",
            None,
            12345,
        ],
    )
    def test_perplexity_background_poll_rejects_invalid_and_traversal_ids(
        self, monkeypatch, bad_id,
    ):
        seen: list[str] = []
        monkeypatch.setattr(
            http, "post", lambda *a, **kw: {"id": bad_id, "status": "in_progress"},
        )
        monkeypatch.setattr(
            http,
            "get",
            lambda url, *a, **kw: (seen.append(url), {"id": "x", "status": "completed"})[1],
        )
        with pytest.raises(http.HTTPError):
            perplexity._poll_agent_background(
                {"model": "sonar-deep-research"},
                {"Authorization": "Bearer dummy-token"},
                {},
            )
        assert seen == []

    def test_perplexity_background_poll_rejects_non_dict_created_and_polled_json(
        self, monkeypatch,
    ):
        monkeypatch.setattr(http, "post", lambda *a, **kw: ["not-a-dict"])
        with pytest.raises(http.HTTPError, match="not a JSON object"):
            perplexity._poll_agent_background(
                {"model": "sonar-deep-research"},
                {"Authorization": "Bearer dummy-token"},
                {},
            )

        seen: list[str] = []
        monkeypatch.setattr(
            http, "post", lambda *a, **kw: {"id": "resp_valid-1.2", "status": "in_progress"},
        )
        monkeypatch.setattr(
            http, "get", lambda url, *a, **kw: (seen.append(url), ["not-a-dict"])[1],
        )
        with pytest.raises(http.HTTPError, match="non-object JSON"):
            perplexity._poll_agent_background(
                {"model": "sonar-deep-research"},
                {"Authorization": "Bearer dummy-token"},
                {},
            )
        assert seen == [f"{perplexity.PERPLEXITY_AGENT_URL}/resp_valid-1.2"]

    @pytest.mark.parametrize(
        "bad_event_id",
        [
            "../../admin",
            "../markets",
            "123/456",
            "..",
            "123?foo=1",
            "123#frag",
            "123%2f456",
        ],
    )
    def test_polymarket_refetch_datum_blocks_path_traversal(
        self, monkeypatch, bad_event_id,
    ):
        seen: list[str] = []
        monkeypatch.setattr(
            http, "request", lambda m, u, **kw: (seen.append(u), {"id": "1", "markets": []})[1],
        )
        item = schema.SourceItem(
            item_id="1",
            source="polymarket",
            title="t",
            body="",
            url="https://polymarket.com/event/x",
            metadata={"event_id": bad_event_id},
        )
        with pytest.raises(ValueError, match="Invalid Polymarket event_id"):
            polymarket.refetch_datum(item, "lead_outcome")
        assert seen == []

    def test_polymarket_refetch_datum_accepts_valid_event_id(self, monkeypatch):
        seen: list[str] = []
        monkeypatch.setattr(
            http,
            "request",
            lambda m, u, **kw: (
                seen.append(u),
                {"id": "evt_123-abc", "slug": "x", "updatedAt": "2026-07-10T12:00:00Z"},
            )[1],
        )
        monkeypatch.setattr(
            polymarket,
            "parse_polymarket_response",
            lambda _payload, **_kwargs: [{"outcome_prices": [["Yes", 0.65]], "end_date": "2026-12-01"}],
        )
        item = schema.SourceItem(
            item_id="1",
            source="polymarket",
            title="t",
            body="",
            url="https://polymarket.com/event/x",
            metadata={"event_id": "evt_123-abc"},
        )
        result = polymarket.refetch_datum(item, "Yes")
        assert seen == [f"{polymarket.GAMMA_EVENTS_URL}/evt_123-abc"]
        assert result["value"] == pytest.approx(0.65)

    @pytest.mark.parametrize(
        "bad_symbol",
        [
            "../../users/me",
            "../AAPL",
            "AAPL/../../admin",
            "..",
            "AAPL?x=1",
            "AAPL#frag",
            "A..B",
            ".AAPL",
        ],
    )
    def test_stocktwits_refetch_datum_blocks_path_traversal(
        self, monkeypatch, bad_symbol,
    ):
        seen: list[str] = []
        monkeypatch.setattr(
            http, "request", lambda m, u, **kw: (seen.append(u), {"messages": []})[1],
        )
        item = schema.SourceItem(
            item_id="1",
            source="stocktwits",
            title="t",
            body="",
            url="",
            metadata={"symbol": bad_symbol},
        )
        with pytest.raises(ValueError, match="Invalid StockTwits symbol"):
            stocktwits.refetch_datum(item, "pct_bullish")
        assert seen == []

    def test_stocktwits_refetch_datum_accepts_valid_dotted_symbol(self, monkeypatch):
        seen: list[str] = []
        monkeypatch.setattr(
            http,
            "request",
            lambda m, u, **kw: (
                seen.append(u),
                {
                    "messages": [
                        {
                            "id": 1,
                            "created_at": "2026-06-15T12:00:00Z",
                            "entities": {"sentiment": {"basic": "Bullish"}},
                        }
                    ],
                    "cursor": {"more": False},
                },
            )[1],
        )
        item = schema.SourceItem(
            item_id="1",
            source="stocktwits",
            title="t",
            body="",
            url="https://stocktwits.com/symbol/BTC.X",
            metadata={"symbol": "BTC.X"},
        )
        result = stocktwits.refetch_datum(item, "pct_bullish")
        assert seen == ["https://api.stocktwits.com/api/2/streams/symbol/BTC.X.json"]
        assert result["value"] == 100

    def test_stocktwits_search_blocks_traversal_symbol_from_resolver(self, monkeypatch):
        monkeypatch.setattr(stocktwits, "detect_symbols", lambda _topic: ["../../users/me"])
        get_mock = mock.Mock(side_effect=AssertionError("_get_json must not run"))
        monkeypatch.setattr(stocktwits, "_get_json", get_mock)

        result = stocktwits.search_stocktwits("test finance stock")
        assert result["messages"] == []
        assert "Invalid StockTwits symbol" in result["error"]
        get_mock.assert_not_called()


# ---------------------------------------------------------------------------
# P1-3: Non-UTF-8 HTTP 200 body handling in http.request / get_text / reddit
# ---------------------------------------------------------------------------


class _BadUtf8Response:
    status = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: bytes = b"caf\xe9 invalid utf-8 \xff\xfe") -> None:
        self._payload = payload
        self._done = False

    def read(self, n: int = -1) -> bytes:
        if self._done:
            return b""
        self._done = True
        return self._payload

    def geturl(self) -> str:
        return "https://example.com/page"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestP13HttpNonUtf8Handling:
    def test_http_request_wraps_unicode_decode_error_in_http_error(self, monkeypatch):
        calls = 0

        def fake_open(req, timeout, **kw):
            nonlocal calls
            calls += 1
            return _BadUtf8Response()

        monkeypatch.setattr(http, "_open_request", fake_open)
        with pytest.raises(http.HTTPError) as exc_info:
            http.request("GET", "https://example.com/page", retries=3, raw=True)
        assert exc_info.value.outcome_state == health.SCHEMA_DRIFT
        assert "Invalid UTF-8 response" in str(exc_info.value)
        assert calls == 1

    def test_http_get_text_returns_none_and_records_failure_on_invalid_utf8(
        self, monkeypatch,
    ):
        monkeypatch.setattr(http, "_open_request", lambda req, timeout, **kw: _BadUtf8Response())
        with http.capture_failures() as failures:
            assert http.get_text("https://example.com/page", retries=1) is None
        assert len(failures) == 1
        assert failures[0].outcome_state == health.SCHEMA_DRIFT

    def test_trendshift_handles_non_utf8_even_when_request_raises_directly(
        self, monkeypatch,
    ):
        monkeypatch.setattr(
            http,
            "request",
            mock.Mock(
                side_effect=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            ),
        )
        items, err = trendshift.fetch_trendshift("ai", "2026-06-01", "2026-07-01")
        assert items == []
        assert err == "Trendshift listing fetch failed"

    def test_reddit_keyless_get_text_returns_none_on_invalid_utf8(self, monkeypatch):
        http.reset_reddit_keyless_memo()
        monkeypatch.setattr(http, "_open_request", lambda req, timeout, **kw: _BadUtf8Response())
        assert (
            http.reddit_keyless_get_text(
                "https://www.reddit.com/r/python/?case=non-utf8", retries=1,
            )
            is None
        )


# ---------------------------------------------------------------------------
# P1-4: Thread-safe bird_x._credentials snapshots during concurrent failover
# ---------------------------------------------------------------------------


class TestP14BirdCredentialsThreadSafety:
    def test_bird_x_subprocess_env_never_observes_torn_credentials(self, monkeypatch):
        for key in ("AUTH_TOKEN", "CT0", "TWITTER_AUTH_TOKEN", "TWITTER_CT0"):
            monkeypatch.delenv(key, raising=False)
        with bird_x._credentials_lock:
            saved = dict(bird_x._credentials)
        stop = threading.Event()
        errors: list[str] = []

        def writer() -> None:
            i = 0
            while not stop.is_set():
                i += 1
                with bird_x._session_lock:
                    bird_x._set_credentials_only(f"tok_{i}", f"ct0_{i}")
                    if i % 5 == 0:
                        bird_x._set_credentials_only(None, None)

        def reader() -> None:
            while not stop.is_set():
                try:
                    env_map = bird_x._subprocess_env()
                    _ = bird_x._has_injected_credentials()
                    _ = bird_x._scrub_credentials("error text")
                except RuntimeError as exc:
                    errors.append(f"RuntimeError: {exc}")
                    stop.set()
                    return
                tok, ct0 = env_map.get("AUTH_TOKEN"), env_map.get("CT0")
                if (
                    tok
                    and ct0
                    and tok.startswith("tok_")
                    and ct0.startswith("ct0_")
                    and tok.removeprefix("tok_") != ct0.removeprefix("ct0_")
                ) or (bool(tok) != bool(ct0)):
                    errors.append(f"Torn pair: AUTH_TOKEN={tok} CT0={ct0}")
                    stop.set()
                    return

        try:
            threads = [
                threading.Thread(target=writer),
                threading.Thread(target=reader),
                threading.Thread(target=reader),
            ]
            for thread in threads:
                thread.start()
            stop.wait(timeout=1.5)
            stop.set()
            for thread in threads:
                thread.join(timeout=2.0)
        finally:
            with bird_x._credentials_lock:
                bird_x._credentials.clear()
                bird_x._credentials.update(saved)

        assert not errors, errors[0]

    def test_bird_x_subprocess_env_does_not_block_while_session_lock_is_held(self):
        with bird_x._credentials_lock:
            saved = dict(bird_x._credentials)
        bird_x.set_credentials("tok_hold", "ct0_hold")
        bird_x._session_lock.acquire()
        try:
            env_map = bird_x._subprocess_env()
            assert env_map["AUTH_TOKEN"] == "tok_hold"
            assert env_map["CT0"] == "ct0_hold"
        finally:
            bird_x._session_lock.release()
            with bird_x._credentials_lock:
                bird_x._credentials.clear()
                bird_x._credentials.update(saved)


# ---------------------------------------------------------------------------
# P1-7: Canonical X status & YouTube URL deduplication
# ---------------------------------------------------------------------------


class TestP17DedupeCanonicalUrls:
    def test_dedupe_merges_alternate_x_permalinks_and_preserves_comments(self):
        a = schema.SourceItem(
            item_id="x1",
            source="x",
            title="Short text",
            body="Short text",
            url="https://x.com/i/web/status/1234567890",
            engagement={"likes": 10},
            metadata={},
        )
        b = schema.SourceItem(
            item_id="x2",
            source="x",
            title="Short text",
            body="Short text",
            author="alice",
            url="https://twitter.com/alice/status/1234567890?s=20",
            engagement={"likes": 100},
            metadata={"top_comments": [{"text": "crucial reply"}]},
        )
        c = schema.SourceItem(
            item_id="x3",
            source="x",
            title="Different framing",
            body="Different framing",
            author="alice",
            url="https://mobile.x.com/alice/status/1234567890/photo/1",
            engagement={"likes": 50},
            metadata={},
        )
        assert fusion.candidate_key(a) == fusion.candidate_key(b) == fusion.candidate_key(c)
        assert dedupe._url_dedupe_key(a) == dedupe._url_dedupe_key(b) == dedupe._url_dedupe_key(c)
        result = dedupe.dedupe_items([a, b, c])
        assert len(result) == 1
        assert result[0].metadata.get("top_comments") == [{"text": "crucial reply"}]
        assert result[0].engagement.get("likes") == 100

    def test_dedupe_merges_alternate_youtube_urls_and_preserves_transcript(self):
        a = schema.SourceItem(
            item_id="y1",
            source="youtube",
            title="Demo",
            body="Demo",
            url="https://youtu.be/dQw4w9WgXcQ",
            engagement={"views": 100},
            metadata={},
        )
        b = schema.SourceItem(
            item_id="y2",
            source="youtube",
            title="Demo (Official HD)",
            body="Demo",
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42",
            engagement={"views": 5000},
            metadata={"transcript_snippet": "Full spoken transcript"},
        )
        c = schema.SourceItem(
            item_id="y3",
            source="youtube",
            title="Clip version",
            body="Clip",
            url="https://www.youtube.com/shorts/dQw4w9WgXcQ",
            engagement={"views": 200},
            metadata={},
        )
        assert fusion.candidate_key(a) == fusion.candidate_key(b) == fusion.candidate_key(c)
        assert dedupe._url_dedupe_key(a) == dedupe._url_dedupe_key(b) == dedupe._url_dedupe_key(c)
        result = dedupe.dedupe_items([a, b, c])
        assert len(result) == 1
        assert result[0].metadata.get("transcript_snippet") == "Full spoken transcript"
        assert result[0].engagement.get("views") == 5000

    def test_dedupe_merges_alternate_podcast_youtube_urls(self):
        a = schema.SourceItem(
            item_id="p1",
            source="podcasts",
            title="Episode 1",
            body="Notes",
            url="https://youtu.be/dQw4w9WgXcQ?si=share123",
            engagement={"views": 50},
            metadata={},
        )
        b = schema.SourceItem(
            item_id="p2",
            source="podcasts",
            title="Episode 1 Full Interview",
            body="Detailed summary",
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=120",
            engagement={"views": 1200},
            metadata={"transcript_snippet": "Podcast transcript excerpt"},
        )
        result = dedupe.dedupe_items([a, b])
        assert len(result) == 1
        assert result[0].metadata.get("transcript_snippet") == "Podcast transcript excerpt"

    def test_dedupe_keeps_distinct_x_statuses_and_youtube_videos_separate(self):
        x1 = schema.SourceItem(
            item_id="x1",
            source="x",
            title="Alpha launch",
            body="Alpha launch",
            url="https://x.com/alice/status/1111111111",
            engagement={},
            metadata={},
        )
        x2 = schema.SourceItem(
            item_id="x2",
            source="x",
            title="Beta launch",
            body="Beta launch",
            url="https://x.com/bob/status/2222222222",
            engagement={},
            metadata={},
        )
        y1 = schema.SourceItem(
            item_id="y1",
            source="youtube",
            title="First video",
            body="First video",
            url="https://youtu.be/dQw4w9WgXcQ",
            engagement={},
            metadata={},
        )
        y2 = schema.SourceItem(
            item_id="y2",
            source="youtube",
            title="Second video",
            body="Second video",
            url="https://youtu.be/abcDEF12345",
            engagement={},
            metadata={},
        )
        assert len(dedupe.dedupe_items([x1, x2])) == 2
        assert len(dedupe.dedupe_items([y1, y2])) == 2
