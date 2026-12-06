"""Offline tests should work on development machines with an HTTP proxy."""

import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest


@pytest.mark.parametrize("existing_no_proxy", [None, "internal.example"])
def test_local_http_fixture_with_ambient_proxy(tmp_path, existing_no_proxy):
    root = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.update({
        "HTTP_PROXY": "http://127.0.0.1:1",
        "http_proxy": "http://127.0.0.1:1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONUTF8": "1",
        "TEST_PROXY_ISOLATION_EXPECT": "yes" if existing_no_proxy else "no",
    })
    environment.pop("NO_PROXY", None)
    environment.pop("no_proxy", None)
    if existing_no_proxy is not None:
        environment["NO_PROXY"] = existing_no_proxy
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
            "tests/test_pr06_http_bounds_ssrf_redos_security.py::"
            "test_http_request_rejects_oversized_body_by_content_length_without_retrying",
            "tests/test_proxy_test_isolation.py::test_child_bypass_preserves_external_routes",
            "--basetemp", str(tmp_path / "inner"),
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_child_bypass_preserves_external_routes():
    expected = os.environ.get("TEST_PROXY_ISOLATION_EXPECT")
    if expected is None:
        pytest.skip("only exercised inside the proxy-isolation subprocess")
    assert urllib.request.proxy_bypass("127.0.0.1")
    assert urllib.request.proxy_bypass("[::1]:1234")
    assert urllib.request.proxy_bypass("internal.example") is (expected == "yes")
    assert not urllib.request.proxy_bypass("external.example")
