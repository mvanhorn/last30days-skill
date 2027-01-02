import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

pytest_plugins = ["tests.network_guard"]

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "last30days" / "scripts"))


_CONFIG_ENV_NAMES = {
    "AUTH_TOKEN", "CT0", "TWITTER_CT0", "SESSION_ID",
    "FROM_BROWSER", "BROWSER_CONSENT", "BROWSER_CDP_URL", "SETUP_COMPLETE",
    "AGENTCOOKIE", "AGENTCOOKIE_CONFIG", "INCLUDE_SOURCES", "EXCLUDE_SOURCES",
    "FUN_LEVEL", "ELI5_MODE", "DEGRADED_TRANSCRIPT_THRESHOLD", "TELEGRAM_SOURCES",
    "OPENAI_MODEL_PIN", "XAI_MODEL_PIN", "OPENAI_BASE_URL", "XAI_BASE_URL",
    "OPENROUTER_BASE_URL", "XIAOHONGSHU_API_BASE",
    "REDDIT_BROWSER_CONSENT", "REDDIT_FROM_BROWSER", "REDDIT_SESSION_OFFERED", "REDDIT_CDP_URL",
}
_CREDENTIAL_SUFFIXES = ("_API_KEY", "_TOKEN", "_KEY", "_SECRET", "_PASSWORD", "_COOKIE")
_HARNESS_ENGINE = (os.environ.get("LAST30DAYS_ENGINE") or "").strip()
_system_which = shutil.which
_system_popen = subprocess.Popen


def _without_credential_tools(command, *args, **kwargs):
    if Path(command).name in {"security", "pass"}:
        return None
    return _system_which(command, *args, **kwargs)


def _isolate_environment(monkeypatch, home):
    for name in list(os.environ):
        if (
            name in _CONFIG_ENV_NAMES
            or name.startswith(("LAST30DAYS_", "BSKY_", "BIRD_"))
            or name.endswith(_CREDENTIAL_SUFFIXES)
        ):
            monkeypatch.delenv(name, raising=False)
    if _HARNESS_ENGINE:
        monkeypatch.setenv("LAST30DAYS_ENGINE", _HARNESS_ENGINE)
    config_dir = home / ".config" / "last30days"
    config_dir.mkdir(parents=True)
    for name, value in {
        "HOME": home,
        "USERPROFILE": home,
        "XDG_CONFIG_HOME": home / ".config",
        "APPDATA": home / "AppData" / "Roaming",
        "LOCALAPPDATA": home / "AppData" / "Local",
        "PASSWORD_STORE_DIR": home / ".password-store",
        "LAST30DAYS_CONFIG_DIR": config_dir,
    }.items():
        monkeypatch.setenv(name, str(value))

    class IsolatedPopen(_system_popen):
        def __init__(self, *args, **kwargs):
            child_env = dict(os.environ if kwargs.get("env") is None else kwargs["env"])
            # Python mocks do not cross process boundaries; Keychain ignores HOME.
            child_env.setdefault("LAST30DAYS_SKIP_KEYCHAIN", "1")
            child_env.setdefault("HOME", str(home))
            child_env.setdefault("USERPROFILE", child_env["HOME"])
            child_env.setdefault("PASSWORD_STORE_DIR", str(Path(child_env["HOME"]) / ".password-store"))
            kwargs["env"] = child_env
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(shutil, "which", _without_credential_tools)
    monkeypatch.setattr(subprocess, "Popen", IsolatedPopen)
    return config_dir


def pytest_configure(config):
    # CONFIG_FILE and other home-relative constants are frozen during collection.
    home = tempfile.TemporaryDirectory(prefix="last30days-tests-")
    config.add_cleanup(home.cleanup)
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)

    # Local test servers are owned by the offline network guard. Keep ambient
    # developer proxies from intercepting those requests, while preserving any
    # effective existing bypasses. Individual proxy tests can still override this.
    bypass = os.environ.get("no_proxy", os.environ.get("NO_PROXY", ""))
    local_bypass = bypass if bypass == "*" else ",".join(
        filter(None, (bypass, "localhost", "127.0.0.1", "::1", "[::1]"))
    )
    patch.setenv("NO_PROXY", local_bypass)
    patch.setenv("no_proxy", local_bypass)
    _isolate_environment(patch, Path(home.name))


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path_factory, monkeypatch):
    """Start each test with empty config, stores, and project discovery inputs.

    Redirect HOME rather than stubbing store lookups: xurl and grok resolve
    auth from plain files under HOME (``~/.xurl/auth.yml``), and
    ``backends._xurl_finding`` calls ``stored_auth_status()`` directly, so a
    stubbed ``has_stored_auth`` still reads a developer's real store. Tests
    that need a populated store write one under the redirected home."""
    from lib import agentcookie, env

    home = tmp_path_factory.mktemp("home")
    config_dir = _isolate_environment(monkeypatch, home)
    monkeypatch.chdir(home)
    monkeypatch.setattr(env, "_config_override", str(config_dir))
    monkeypatch.setattr(env, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(env, "CONFIG_FILE", config_dir / ".env")
    # The sidecar role path is captured at import; keep every test on its own
    # synthetic home even when admission starts consulting that role file.
    monkeypatch.setattr(
        agentcookie, "_DEFAULT_CONFIG_PATH", home / ".config" / "agentcookie" / "config.json"
    )


@pytest.fixture(autouse=True)
def _unthrottled_reddit_keyless(monkeypatch):
    """The real limiter is process-global, so tests inherited a drained bucket and slept.
    Only burst changes (rate stays real for wait-allowance math); throttle tests install their own."""
    from lib import http

    monkeypatch.setattr(
        http,
        "REDDIT_KEYLESS_LIMITER",
        http.RateLimiter(rate_per_sec=http.DEFAULT_REDDIT_KEYLESS_RATE, burst=10_000),
    )


@pytest.fixture(autouse=True)
def _no_arctic_network():
    """Default Arctic transport collaborators to no-ops outside adapter tests."""
    with mock.patch("lib.reddit_arctic.fetch_scores", return_value={}), \
         mock.patch("lib.reddit_arctic.fetch_listings", return_value=[]), \
         mock.patch("lib.reddit_arctic.fetch_post_comments", return_value=[]):
        yield


@pytest.fixture(autouse=True)
def _no_podcasts_network():
    """Prevent offline pipeline tests from launching live yt-dlp/VTT fetches
    when a host plan backfills ``podcasts`` on machines with yt-dlp on PATH.
    Adapter tests override this fixture."""
    with mock.patch(
        "lib.podcasts.search_podcasts",
        return_value={"items": [], "error": None, "meta": {}},
    ):
        yield


@pytest.fixture(autouse=True)
def _no_rust_core_download():
    """Prevent offline unit tests from hitting GitHub Releases for last30days-core."""
    with mock.patch(
        "lib.rust_accel._https_fetch_bytes",
        side_effect=OSError("offline test: release binary download disabled"),
    ):
        yield


@pytest.fixture(autouse=True)
def _no_reddit_web_floor():
    """The Reddit lane's web floor searches the web for every run, so any
    in-process Reddit run would reach the network. Default it to finding
    nothing, with fresh per-run state; its own tests override this fixture."""
    from lib import reddit_discover, web_search_keyless

    reddit_discover.reset_run_state()
    web_search_keyless.reset_rung_health()
    with mock.patch(
        "lib.reddit_discover.web_refs", side_effect=lambda *_a, **_k: reddit_discover.WebFloor(),
    ):
        yield
    reddit_discover.reset_run_state()
    web_search_keyless.reset_rung_health()


@pytest.fixture(autouse=True)
def _isolated_reddit_health():
    """Reddit path health persists to reddit-health.json in the config dir,
    which _isolated_config already points at this test's own tmp home, and
    keeps per-run states in module memory. Start and end every test with
    neither, so a skip one test records never steers another."""
    from lib import reddit_health

    reddit_health.reset_run_state()
    yield
    reddit_health.reset_run_state()


@pytest.fixture(autouse=True)
def _isolated_reddit_session(monkeypatch):
    """The logged-in Reddit session is resolved once per run in module memory,
    and its limiter is process-global. Start every test with no session and a
    bucket deep enough that no test waits; pacing tests build their own."""
    from lib import http, reddit_session

    reddit_session.reset_run_state()
    monkeypatch.setattr(
        http, "REDDIT_SESSION_LIMITER", http.RateLimiter(http.REDDIT_SESSION_RATE, burst=10_000),
    )
    yield
    reddit_session.reset_run_state()


@pytest.fixture(autouse=True)
def _no_reddit_kept_thread_comments():
    """The post-ranking comment pass fetches reddit.com for every kept Reddit
    thread, so any in-process run that keeps one would reach the network.
    Default it to a no-op; its own tests override this fixture."""
    with mock.patch(
        "lib.reddit_keyless.enrich_source_items", side_effect=lambda items, **_kwargs: items,
    ):
        yield


@pytest.fixture(autouse=True)
def _treg_calls_are_paid(monkeypatch):
    """treg tries ``<route>:free`` before the paid call on its free routes,
    which would add a request to every recorded treg exchange. Default to the
    paid call alone; the free calls' own tests in ``test_treg.py`` open the
    routes again."""
    from lib import treg

    monkeypatch.setattr(treg, "FREE_ROUTES", frozenset())


@pytest.fixture(autouse=True)
def _no_company_lookup_network(monkeypatch):
    """The company lookup needs no key and runs for every company-shaped topic,
    so any in-process engine run would reach Wikidata. Default its HTTP seam to
    "no match"; the resolver's own tests replace ``get`` on the same seam."""
    from types import SimpleNamespace

    from lib import company_resolve

    monkeypatch.setattr(
        company_resolve, "http", SimpleNamespace(get=lambda *_args, **_kwargs: {"search": []}),
    )


@pytest.fixture(autouse=True)
def _no_patent_search_network(monkeypatch):
    """The patent lane needs no key either, so a company run would reach USPTO.
    Default its HTTP seam to a session whose searches find nothing; the lane's
    own tests replace the seam."""
    from types import SimpleNamespace

    from lib import http, patents

    def post(url, *_args, **_kwargs):
        if url.endswith("/session"):
            return {"userCase": {"caseId": 1}}, {"x-access-token": "test-token"}
        return {"numFound": 0, "patents": []}

    monkeypatch.setattr(
        patents, "http", SimpleNamespace(
            post=post, get=post, HTTPError=http.HTTPError,
            classify_failure=http.classify_failure,
        ),
    )


@pytest.fixture(autouse=True)
def _no_ambient_grok_cli():
    """Default the grok CLI to absent so no test resolves it from the developer's
    own machine. grok is a new X-chain backend whose availability is a plain
    filesystem check, so a machine with it installed and signed in would
    otherwise silently change chain resolution in every existing X test.
    Tests that exercise grok stub these themselves (test_grok_x,
    test_backend_descriptors._x_env) and override this by patching inside the
    test body."""
    # Stub the input (PATH resolution), not the logic: has_stored_auth and
    # _is_available_uncached then both resolve absent on their own, leaving the
    # module's real control flow intact for tests that exercise it.
    with mock.patch("lib.grok_x.binary_path", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _grok_audit_passes():
    """Tests that fake the grok subprocess fake a build, not a binary on disk,
    so the per-build tool-boundary audit cannot run against it. Default the
    verdict to pass; tests/test_grok_audit.py and the boundary tests exercise
    the real audit and verdict cache themselves."""
    from lib import grok_audit

    with mock.patch("lib.grok_audit.verdict_for", return_value=grok_audit.Verdict(grok_audit.PASS)):
        yield


@pytest.fixture(autouse=True)
def _reset_probe_caches():
    """The doctor stack memoizes probe results in module-level dicts (safe for
    the one-shot CLI process, wrong across tests). Clear them around every test
    so a probe cached by one test can never leak into another. The jobs
    lane's robots.txt rules are kept per host for a run the same way."""
    from lib import grok_x, health, xurl_x
    from lib.job_boards import robots

    health.clear_dependency_probe_cache()
    xurl_x.clear_availability_cache()
    grok_x.clear_availability_cache()
    robots.clear_cache()
    yield
    health.clear_dependency_probe_cache()
    xurl_x.clear_availability_cache()
    grok_x.clear_availability_cache()
    robots.clear_cache()

@pytest.fixture(autouse=True)
def _reset_reddit_keyless_memo():
    """The run memos (Reddit keyless and ScrapeCreators, source fetches) live for one command; tests are their own commands."""
    from lib import fetch_memo as _fetch_memo
    from lib import http as _http
    from lib import reddit as _reddit

    from lib import reddit_arctic as _reddit_arctic
    from lib import reddit_search as _reddit_search

    def _reset():
        _http.reset_reddit_keyless_memo()
        _reddit.reset_scrapecreators_memo()
        _reddit_arctic.reset_memo()
        _reddit_search.reset_run_state()
        _fetch_memo.reset()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _no_ambient_agent_host(monkeypatch):
    """Strip agent-host markers so the LAW 7 host-plan gate stays off.

    Contributors mostly run this suite from inside Claude Code or Codex, whose
    shells export CLAUDECODE / CODEX_* markers that CI never has. Tests that
    exercise the gate set these themselves.
    """
    from lib import env as _env
    from lib import quality_nudge as _quality_nudge

    for name in (
        *_env.AGENT_HOST_ENV_VARS,
        *_quality_nudge.INTERACTIVE_STAR_PROMPT_HOST_ENV_VARS,
        _env.HOST_AGENT_VAR,
        _env.X_HOST_VAR,
        _env.ALLOW_ENGINE_PLAN_VAR,
    ):
        monkeypatch.delenv(name, raising=False)
    yield
