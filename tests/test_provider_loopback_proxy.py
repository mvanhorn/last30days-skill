"""Loopback provider endpoints must not send bearer tokens through a proxy."""

from __future__ import annotations

import http.server as stdlib_http
import json
import threading
import urllib.error
import urllib.request

import pytest

from lib import http, perplexity, providers, tiktok, xai_x


@pytest.fixture
def serve():
    running = []

    def start(*, reply="direct", payload=None, redirect_to=None):
        requests = []

        class Handler(stdlib_http.BaseHTTPRequestHandler):
            def do_POST(self):
                self._respond()

            def do_GET(self):
                self._respond()

            def _respond(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                requests.append(
                    (self.command, self.path, {key.lower(): value for key, value in self.headers.items()})
                )
                if redirect_to:
                    self.send_response(302)
                    self.send_header("Location", redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps(payload if payload is not None else {"output_text": reply}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = stdlib_http.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        running.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}", requests

    yield start

    for server, thread in reversed(running):
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _enable_proxy(monkeypatch, proxy_url):
    monkeypatch.setenv("HTTP_PROXY", proxy_url)
    monkeypatch.setenv("http_proxy", proxy_url)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setattr(
        http, "_opener", urllib.request.build_opener(http._StripAuthOnCrossOriginRedirect)
    )


@pytest.mark.parametrize(
    "key,client,route,host",
    [
        ("OPENAI_BASE_URL", providers.OpenAIClient, "/v1/responses", "127.0.0.1"),
        ("OPENAI_BASE_URL", providers.OpenAIClient, "/v1/responses", "localhost"),
        ("XAI_BASE_URL", providers.XAIClient, "/v1/responses", "127.0.0.1"),
        ("OPENROUTER_BASE_URL", providers.OpenRouterClient, "/v1/chat/completions", "127.0.0.1"),
    ],
)
def test_loopback_provider_request_bypasses_proxy(key, client, route, host, monkeypatch, serve):
    endpoint, endpoint_requests = serve()
    proxy, proxy_requests = serve(reply="proxy")
    _enable_proxy(monkeypatch, proxy)
    monkeypatch.setenv(key, endpoint.replace("127.0.0.1", host, 1) + "/v1")

    assert client("dummy-key").generate_text("model", "prompt") == "direct"
    assert proxy_requests == []
    assert len(endpoint_requests) == 1
    method, path, headers = endpoint_requests[0]
    assert (method, path) == ("POST", route)
    assert headers["authorization"] == "Bearer dummy-key"


def test_loopback_redirect_strips_bearer_and_stays_off_proxy(monkeypatch, serve):
    target, target_requests = serve()
    source, source_requests = serve(redirect_to=target + "/result")
    proxy, proxy_requests = serve(reply="proxy")
    _enable_proxy(monkeypatch, proxy)
    monkeypatch.setenv("OPENAI_BASE_URL", source + "/v1")

    assert providers.OpenAIClient("dummy-key").generate_text("model", "prompt") == "direct"
    assert proxy_requests == []
    assert len(source_requests) == 1
    assert source_requests[0][2]["authorization"] == "Bearer dummy-key"
    assert len(target_requests) == 1
    assert target_requests[0][1] == "/result"
    assert "authorization" not in target_requests[0][2]


def test_loopback_provider_request_does_not_change_other_proxy_routes(monkeypatch, serve):
    endpoint, endpoint_requests = serve()
    proxy, proxy_requests = serve(reply="proxy")
    _enable_proxy(monkeypatch, proxy)
    monkeypatch.setenv("OPENAI_BASE_URL", endpoint + "/v1")

    assert providers.OpenAIClient("dummy-key").generate_text("model", "prompt") == "direct"
    assert proxy_requests == []
    assert http.get(endpoint + "/status", retries=1) == {"output_text": "proxy"}
    assert len(endpoint_requests) == 1
    assert len(proxy_requests) == 1
    assert "authorization" not in proxy_requests[0][2]


def test_xai_x_search_loopback_override_bypasses_proxy(monkeypatch, serve):
    endpoint, endpoint_requests = serve()
    proxy, proxy_requests = serve(reply="proxy")
    _enable_proxy(monkeypatch, proxy)
    monkeypatch.setenv("XAI_BASE_URL", endpoint + "/v1")

    response = xai_x.search_x(
        "dummy-key", "model", "topic", "2026-09-01", "2026-10-01", depth="quick"
    )

    assert response == {"output_text": "direct"}
    assert proxy_requests == []
    assert len(endpoint_requests) == 1
    assert endpoint_requests[0][0:2] == ("POST", "/v1/responses")
    assert endpoint_requests[0][2]["authorization"] == "Bearer dummy-key"


def test_openrouter_sonar_loopback_override_bypasses_proxy(monkeypatch, serve):
    endpoint, endpoint_requests = serve(
        payload={"choices": [{"message": {"content": "direct"}}]}
    )
    proxy, proxy_requests = serve(
        payload={"choices": [{"message": {"content": "proxy"}}]}
    )
    _enable_proxy(monkeypatch, proxy)
    monkeypatch.setenv("OPENROUTER_BASE_URL", endpoint + "/v1")

    items, _ = perplexity._openrouter_sonar_search(
        "topic", ("2026-09-01", "2026-10-01"), "dummy-key", deep=False
    )

    assert items[0]["snippet"] == "direct"
    assert proxy_requests == []
    assert len(endpoint_requests) == 1
    assert endpoint_requests[0][0:2] == ("POST", "/v1/chat/completions")
    assert endpoint_requests[0][2]["authorization"] == "Bearer dummy-key"


def test_scrapecreators_loopback_override_bypasses_proxy(monkeypatch, serve):
    """SCRAPECREATORS_BASE_URL carries its key in X-api-key, so it needs the
    same loopback bypass the bearer-based providers already have."""
    endpoint, endpoint_requests = serve(payload={"aweme_list": [{"id": "1"}]})
    proxy, proxy_requests = serve(reply="proxy")
    _enable_proxy(monkeypatch, proxy)
    monkeypatch.setenv("SCRAPECREATORS_BASE_URL", endpoint)

    assert tiktok._hashtag_search("audit", token="dummy-key") == [{"id": "1"}]
    assert proxy_requests == []
    assert len(endpoint_requests) == 1
    method, path, headers = endpoint_requests[0]
    assert (method, path) == ("GET", "/v1/tiktok/search/hashtag?hashtag=audit")
    assert headers["x-api-key"] == "dummy-key"


def test_scrapecreators_owned_get_loopback_override_bypasses_proxy(monkeypatch, serve):
    """Owned GET (used by YouTube transcripts) must also bypass HTTP_PROXY for
    loopback provider overrides so X-api-key stays on the local connection."""
    import time

    endpoint, endpoint_requests = serve(payload={"transcript": "direct"})
    proxy, proxy_requests = serve(reply="proxy")
    _enable_proxy(monkeypatch, proxy)

    result = http.get(
        f"{endpoint}/v1/youtube/video/transcript",
        headers={"x-api-key": "dummy-key"},
        timeout=5,
        retries=1,
        deadline_monotonic=time.monotonic() + 10.0,
        owned_get=True,
    )

    assert result == {"transcript": "direct"}
    assert proxy_requests == []
    assert len(endpoint_requests) == 1
    method, path, headers = endpoint_requests[0]
    assert (method, path) == ("GET", "/v1/youtube/video/transcript")
    assert headers["x-api-key"] == "dummy-key"


def test_get_text_failure_log_masks_credential_query_params(monkeypatch, capsys):
    """A failed fetch logs its URL; credential query params must be masked."""
    monkeypatch.setenv("LAST30DAYS_DEBUG", "1")

    def _fail_open(*_args, **_kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(http, "_open_request", _fail_open)
    url = "http://127.0.0.1:8080/feed?api_key=DUMMY-SECRET-1234"
    assert http.get_text(url, timeout=1, retries=1) is None

    logged = capsys.readouterr().err
    get_text_lines = [line for line in logged.splitlines() if "get_text failed" in line]
    assert get_text_lines, logged
    assert all("DUMMY-SECRET-1234" not in line for line in get_text_lines)
    assert any("api_key=%3Credacted%3E" in line or "api_key=<redacted>" in line for line in get_text_lines)


def test_get_text_failure_log_omits_unparseable_url_with_secret(monkeypatch, capsys):
    """Malformed URLs that fail urlsplit must never be logged raw with secrets."""
    monkeypatch.setenv("LAST30DAYS_DEBUG", "1")
    monkeypatch.setattr(
        http,
        "request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(http.HTTPError("invalid URL")),
    )
    malformed = "http://[::1/feed?api_key=DUMMY-SECRET-5678"
    assert http.get_text(malformed, timeout=1, retries=1) is None

    logged = capsys.readouterr().err
    assert "DUMMY-SECRET-5678" not in logged
    assert "<unparseable url>" in logged

@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:4000/v1",
        "http://127.0.0.1:4000/v1",
        "http://host.docker.internal:4000/v1",
        "http://gateway.docker.internal:4000/v1",
    ],
)
def test_loopback_http_url_accepts_docker_host_gateway(url):
    """Docker's host-gateway aliases are local: their provider keys must bypass the proxy."""
    assert http._is_loopback_http_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://host.docker.internal.evil.example:4000/v1",
        "http://gateway.docker.internal.evil.example:4000/v1",
        "https://host.docker.internal:4000/v1",
    ],
)
def test_loopback_http_url_rejects_lookalike_and_secure_scheme(url):
    """Only the exact aliases over plaintext http qualify."""
    assert not http._is_loopback_http_url(url)
