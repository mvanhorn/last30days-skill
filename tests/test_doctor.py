"""U4: unified `doctor` command (lib/doctor.py + topic-word dispatch).

Covers the plan's U4 scenarios:
  1. Fully keyless env -> free sources (reddit, hackernews, polymarket,
     github) tier ok; key-gated sources tier off with prescriptions; exit 0.
  2. `--json` per-source shape for every registered source (chained and
     single-backend), tier/status rollup rows asserted.
  3. One probe timing out -> that source status `timeout`, tier `error`,
     all other sources still render (plus per-source exception isolation).
  4. No-secrets invariant: seeded fake credentials never appear in text or
     JSON output.
  5. Topic-word dispatch: `doctor` triggers the report; a longer research
     topic containing the word does not (setup's exact-match collision rule).
  6. Native-search host + no web keys -> web tier off with a host-native
     note, never a false-alarm error.
"""

import datetime
import io
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import last30days as cli
from lib import backends, digg, doctor, env, grok_x, health, http, prescriptions, reddit_health, setup_wizard

BIRD_STATUS_OFF = {
    "installed": False,
    "authenticated": False,
    "username": None,
    "can_install": True,
}

# Obvious dummies only (repo security hygiene).
FAKE_SECRETS = {
    "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
    "XAI_API_KEY": "dummy-xai-secret-000",
    "BRAVE_API_KEY": "dummy-brave-secret-000",
    "GROQ_API_KEY": "dummy-groq-secret-000",
    "AUTH_TOKEN": "dummy-auth-token-secret-000",
    "CT0": "dummy-ct0-secret-000",
    "BSKY_HANDLE": "dummy.example.social",
    "BSKY_APP_PASSWORD": "dummy-bsky-secret-000",
    "TRUTHSOCIAL_TOKEN": "dummy-truth-secret-000",
    "GITHUB_TOKEN": "dummy-github-secret-000",
    "X_BEARER_TOKEN": "dummy-x-bearer-secret-000",
}

VALID_TIERS = {"ok", "warn", "off", "error"}
VALID_STATUSES = {
    "ok", "degraded", "opt-in", "unconfigured", "missing", "broken", "timeout", "error",
}
# The R1 rollup table, row by row.
TIER_BY_STATUS = {
    "ok": "ok",
    "degraded": "warn",
    "opt-in": "off",
    "unconfigured": "off",
    "missing": "error",
    "broken": "error",
    "timeout": "error",
    "error": "error",
}


def test_remote_yt_dlp_route_does_not_require_a_local_probe(monkeypatch):
    key = "LAST30DAYS_YOUTUBE_SSH_HOST"
    monkeypatch.delenv(key, raising=False)
    config = {key: "remote-media"}
    monkeypatch.setattr(doctor, "_probeable_sources", lambda: ("youtube", "podcasts"))
    with mock.patch.object(health, "probe_dependency", side_effect=_probe_dep()) as probe:
        record = doctor._youtube_record(config)
        assert record["status"] == health.OK
        assert "remote-media" in record["note"]
        assert "unverified" in record["note"]
        assert doctor._probe_sources(config, 1) == {}
        probe.assert_not_called()
        assert doctor._config_fingerprint(config) != doctor._config_fingerprint({})
        assert doctor._youtube_record({key: "-invalid"})["status"] != health.OK


def _probe_dep(status_map=None, default_status=health.MISSING):
    """Fake health.probe_dependency honoring a per-name status map."""
    status_map = status_map or {}

    def fake(name, timeout=health.PROBE_TIMEOUT):
        status = status_map.get(name, default_status)
        if status == health.OK:
            return health.DependencyProbe(name=name, status=health.OK, detail=f"{name} 1.0.0")
        return health.DependencyProbe(
            name=name,
            status=status,
            detail=f"{name} probe simulated {status}",
            prescription=(
                f"install {name}" if status == health.MISSING else f"reinstall {name}"
            ),
            owner_pkg_manager="brew",
        )

    return fake


class _Hermetic:
    """Context manager stack making doctor runs machine-independent."""

    def __init__(self, probe_map=None, default_status=health.MISSING):
        # yt-dlp now backs YouTube comments (free, keyless), so the comment
        # gate reads env.is_ytdlp_available() -> shutil.which on the real host.
        # Pin it to the same yt-dlp the probe_map declares, or doctor's comment
        # branch would silently depend on whether the dev box has yt-dlp.
        ytdlp_ok = (probe_map or {}).get("yt-dlp", default_status) == health.OK
        self._patches = [
            mock.patch("lib.health.probe_dependency", _probe_dep(probe_map, default_status)),
            mock.patch("lib.env.is_ytdlp_available", return_value=ytdlp_ok),
            # env.is_ytdlp_available() is a thin wrapper over
            # youtube_yt.is_ytdlp_installed(). The keyless shortform fallback
            # probe (is_shortform_oss_available) calls the youtube_yt symbol
            # directly, so pin that one too or the result depends on whether
            # the host actually has yt-dlp on PATH.
            mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=ytdlp_ok),
            # Never read the real digg-pp-cli's help text. Tests of an older
            # Digg CLI override this.
            mock.patch("lib.digg.cli_searches_all_topics", return_value=True),
            mock.patch("lib.bird_x.is_bird_installed", return_value=False),
            mock.patch("lib.bird_x.set_credentials", lambda *a, **k: None),
            mock.patch("lib.bird_x.get_bird_status", return_value=dict(BIRD_STATUS_OFF)),
            # The doctor path is local-only for xurl: the live `xurl whoami`
            # network check must never run (no-network guarantee).
            mock.patch(
                "lib.xurl_x.is_available",
                side_effect=AssertionError(
                    "doctor path ran the live `xurl whoami` network check"
                ),
            ),
            mock.patch("lib.xurl_x.has_stored_auth", return_value=False),
            mock.patch(
                "lib.xurl_x.stored_auth_status",
                return_value=("missing", "no token store at ~/.xurl"),
            ),
            mock.patch("lib.backends.which", lambda name: None),
            # Hermetic library: never glob the user's real saved-research dir.
            # Tests that assert a specific brief count override this.
            mock.patch("lib.doctor._count_saved_briefs", return_value=0),
            # Hermetic run-evidence: never read the user's real last-report.json.
            # Tests that inject run evidence override this with a temp file.
            mock.patch("lib.doctor._last_report_path", return_value=None),
            # Hermetic live probe: never make a real network call. Tests that
            # exercise probing override this with canned results.
            mock.patch("lib.doctor._probe_sources", return_value={}),
            # FTS5 is present on CI/dev SQLite; pin it so the library record's
            # branch is deterministic regardless of the host's SQLite build.
            mock.patch("lib.library_index.fts5_available", return_value=True),
            # Snapshot os.environ so the CLAUDECODE scrub below is restored on
            # exit. The real test shell (Claude Code) sets CLAUDECODE=1, which
            # would otherwise make doctor's host-native web detection fire in
            # every test and mask the keyless-degraded path. Tests that want the
            # host-native path pass CLAUDECODE explicitly in their config dict.
            mock.patch.dict(os.environ, {}, clear=False),
        ]

    def __enter__(self):
        for p in self._patches:
            p.start()
        os.environ.pop("CLAUDECODE", None)
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False


def _build(config, **kwargs):
    with _Hermetic(**kwargs):
        return doctor.build_report(dict(config))


def _run_cli_doctor(argv, config):
    with _Hermetic(), \
         mock.patch.object(cli.env, "get_config", return_value=dict(config)), \
         mock.patch.object(sys, "argv", ["last30days.py"] + argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = cli.main()
    return rc, stdout.getvalue()


class KeylessEnvironment(unittest.TestCase):
    """Scenario 1: fully keyless env."""

    def setUp(self):
        self.report = _build({})

    def test_free_sources_tier_ok(self):
        for name in ("reddit", "hackernews", "polymarket", "github"):
            self.assertEqual("ok", self.report["sources"][name]["tier"], name)
            self.assertEqual("ok", self.report["sources"][name]["status"], name)

    def test_key_gated_sources_off_with_prescriptions(self):
        for name in ("x", "tiktok", "instagram", "threads", "bluesky", "truthsocial"):
            record = self.report["sources"][name]
            self.assertEqual("off", record["tier"], name)
            self.assertIn(record["status"], ("unconfigured", "opt-in"), name)
            self.assertTrue(record["fix"], f"{name} must carry a fix prescription")

    def test_youtube_off_when_ytdlp_missing_and_no_key(self):
        record = self.report["sources"]["youtube"]
        self.assertEqual("off", record["tier"])
        self.assertEqual("unconfigured", record["status"])
        self.assertTrue(record["fix"])

    def test_web_keyless_floor_is_degraded_not_error(self):
        record = self.report["sources"]["web"]
        self.assertEqual("warn", record["tier"])
        self.assertEqual("degraded", record["status"])
        self.assertEqual("keyless", record["active_backend"])

    def test_cli_exit_code_zero_even_with_problems(self):
        rc, out = _run_cli_doctor(["doctor"], {})
        self.assertEqual(0, rc)
        self.assertIn("last30days doctor", out)


class PerplexityKeyBoundary(unittest.TestCase):
    def test_openrouter_only_enables_sonar_fallback(self):
        record = _build(
            {
                "OPENROUTER_API_KEY": "dummy-openrouter-secret-000",
                "INCLUDE_SOURCES": "perplexity",
            }
        )["sources"]["perplexity"]

        self.assertEqual("ok", record["status"])
        self.assertIn("PERPLEXITY_API_KEY", record["requires"])
        self.assertIn("OPENROUTER_API_KEY", record["requires"])

    def test_direct_perplexity_key_with_opt_in_is_ready(self):
        record = _build(
            {
                "PERPLEXITY_API_KEY": "dummy-perplexity-secret-000",
                "INCLUDE_SOURCES": "perplexity",
            }
        )["sources"]["perplexity"]

        self.assertEqual("ok", record["status"])


class GitHubAuthDetection(unittest.TestCase):
    """GitHub doctor auth must mirror the real fetcher token source."""

    def test_github_env_token_without_gh_reports_authenticated_tier(self):
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "dummy-github-secret-000"}), \
             mock.patch("lib.doctor.shutil.which", return_value=None):
            record = _build({})["sources"]["github"]

        self.assertEqual("ok", record["tier"])
        self.assertEqual("ok", record["status"])
        self.assertEqual("authenticated tier (GITHUB_TOKEN or gh CLI)", record["detail"])

    def test_github_without_env_token_or_gh_reports_unauthenticated_tier(self):
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": ""}), \
             mock.patch("lib.doctor.shutil.which", return_value=None):
            record = _build({})["sources"]["github"]

        self.assertEqual("ok", record["tier"])
        self.assertEqual("ok", record["status"])
        self.assertIn("unauthenticated REST tier", record["detail"])


class UnconfiguredXWithBrokenNode(unittest.TestCase):
    """F9 repro: no X configuration + a broken node runtime must read as
    off/unconfigured with the cookie fix on bird — never a configured-but-
    broken error carrying a node prescription."""

    def test_x_rolls_up_off_with_cookie_prescription(self):
        report = _build({}, probe_map={"node": health.BROKEN})
        record = report["sources"]["x"]
        self.assertEqual("off", record["tier"])
        self.assertEqual("unconfigured", record["status"])
        bird = next(b for b in record["backends"] if b["name"] == "bird")
        self.assertEqual("missing", bird["status"])
        self.assertIn("cookie", (bird["detail"] + bird["fix"]).lower())
        self.assertNotIn("node", bird["fix"].lower())


class CookieBackedXReadiness(unittest.TestCase):
    """U2: when bird is installed and FROM_BROWSER will authenticate X at run
    time, doctor reports X as Ready (not Off) with an honest, unverified note -
    matching the real run behavior where browser cookies serve X fine even
    though diagnose loads config in plan_only mode."""

    def test_x_ready_when_bird_installed_and_from_browser(self):
        with _Hermetic(probe_map={"node": health.OK}), mock.patch("lib.bird_x.is_bird_installed", return_value=True):
            report = doctor.build_report({"FROM_BROWSER": "auto"})
        record = report["sources"]["x"]
        self.assertEqual("ok", record["tier"])
        self.assertEqual("ok", record["status"])
        note = record["note"].lower()
        self.assertIn("browser cookies", note)
        self.assertIn("not verified", note)
        self.assertIn("xai_api_key", note)

    def test_last_setup_permission_denial_overrides_unverified_cookie_prediction(self):
        config = {
            "FROM_BROWSER": "edge", "BROWSER_CONSENT": "true",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        }
        with _Hermetic(), mock.patch(
            "lib.bird_x.is_bird_installed", return_value=True
        ), mock.patch(
            "lib.cookie_extract.extract_cookies",
            side_effect=AssertionError("doctor read cookies"),
        ):
            record = doctor._x_record(config)
        self.assertEqual("error", record["tier"])
        self.assertIn("Last setup", record["note"])
        self.assertIn("permission denied", record["note"])
        self.assertIn("AUTH_TOKEN", record["fix"])

    def test_last_setup_denial_preserves_exclusive_xurl_pin_repair(self):
        config = {
            "LAST30DAYS_X_BACKEND": "xurl",
            "FROM_BROWSER": "edge", "BROWSER_CONSENT": "true",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        }
        with _Hermetic():
            record = doctor._x_record(config)
        self.assertTrue(record["pinned"])
        self.assertIn("xurl", record["fix"].lower())
        self.assertIn("Last setup", record["note"])

    def test_discovery_stat_denial_reaches_setup_and_no_read_doctor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profiles = Path(temp_dir)
            profile = profiles / "default"
            profile.mkdir()
            blocked = profile / "cookies.sqlite"
            blocked.touch()
            real_stat = Path.stat
            real_is_file = Path.is_file

            def guarded_stat(path, *args, **kwargs):
                if path == blocked:
                    raise PermissionError(1, "Operation not permitted", str(path))
                return real_stat(path, *args, **kwargs)

            def simulated_py314_is_file(path, *args, **kwargs):
                if path == blocked:
                    return False
                return real_is_file(path, *args, **kwargs)

            with mock.patch("lib.cookie_extract._get_firefox_profiles_dir", return_value=profiles), mock.patch(
                "lib.cookie_extract._is_wsl", return_value=False
            ), mock.patch.object(
                Path, "stat", guarded_stat
            ), mock.patch.object(Path, "is_file", simulated_py314_is_file), mock.patch(
                "lib.setup_wizard.shutil.which", return_value="/usr/bin/fake"
            ), mock.patch("lib.setup_wizard._install_digg_cli", return_value=(True, "already_installed", "", "")), mock.patch(
                "lib.setup_wizard.install_default_pp_sources", return_value={}
            ), mock.patch("lib.setup_wizard.brightdata_status", return_value={}):
                results = setup_wizard.run_auto_setup(
                    {"FROM_BROWSER": "firefox"}, allow_browser_cookies=True
                )
            self.assertEqual(["firefox"], results["x_cookie_access_denied"], results)
            self.assertIn("permission denied", setup_wizard.get_setup_status_text(results).lower())
            config = {
                "FROM_BROWSER": "firefox",
                "BROWSER_CONSENT": "true",
                "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "firefox",
            }
            with _Hermetic(), mock.patch(
                "lib.cookie_extract.extract_cookies",
                side_effect=AssertionError("doctor read cookies"),
            ):
                record = doctor._x_record(config)
            self.assertEqual("error", record["tier"])
            self.assertIn("Last setup", record["note"])

    def test_manual_cookie_pair_supersedes_last_setup_denial(self):
        config = {
            "FROM_BROWSER": "edge", "BROWSER_CONSENT": "true",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
            "AUTH_TOKEN": "dummy-auth-token", "CT0": "dummy-ct0",
        }
        with _Hermetic(probe_map={"node": health.OK}), mock.patch(
            "lib.bird_x.is_bird_installed", return_value=True
        ):
            record = doctor._x_record(config)
        self.assertEqual("ok", record["tier"])
        self.assertNotIn("permission denied", record["note"])

    def test_denial_after_auto_setup_is_visible_without_from_browser(self):
        config = {
            "BROWSER_CONSENT": "true",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        }
        with _Hermetic(), mock.patch(
            "lib.cookie_extract.extract_cookies",
            side_effect=AssertionError("doctor read cookies"),
        ):
            record = doctor._x_record(config)
        self.assertEqual("error", record["tier"])
        self.assertIn("Last setup", record["note"])

    def test_other_source_browser_selection_does_not_hide_x_denial(self):
        config = {
            "FROM_BROWSER": "chrome", "BROWSER_CONSENT": "true",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        }
        with _Hermetic(), mock.patch("lib.bird_x.is_bird_installed", return_value=True):
            record = doctor._x_record(config)
        self.assertEqual("error", record["tier"])
        self.assertIn("edge", record["note"])

    def test_refused_browser_access_suppresses_old_denial_marker(self):
        config = {
            "FROM_BROWSER": "off", "BROWSER_CONSENT": "false",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        }
        with _Hermetic():
            record = doctor._x_record(config)
        self.assertNotIn("permission denied", record.get("note", ""))

    def test_denial_marker_invalidates_cached_doctor_result(self):
        before = doctor._config_fingerprint({"FROM_BROWSER": "edge"})
        after = doctor._config_fingerprint({
            "FROM_BROWSER": "edge", "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        })
        assert before != after

    def test_x_stays_off_when_bird_installed_but_no_consent(self):
        # bird installed but FROM_BROWSER=off -> no cookie path -> genuinely off.
        with _Hermetic(), mock.patch("lib.bird_x.is_bird_installed", return_value=True):
            report = doctor.build_report({"FROM_BROWSER": "off"})
        record = report["sources"]["x"]
        self.assertEqual("off", record["tier"])
        self.assertEqual("unconfigured", record["status"])

    def test_x_stays_off_when_consent_but_bird_missing(self):
        # FROM_BROWSER set but bird not installed -> no runtime path -> off.
        report = _build({"FROM_BROWSER": "auto"})
        record = report["sources"]["x"]
        self.assertEqual("off", record["tier"])
        self.assertEqual("unconfigured", record["status"])


class SidecarOptInHint(unittest.TestCase):
    """A present, unadmitted sidecar has an actionable, no-cookie-read hint."""

    def _record(self, config=None, *, present=True, system="Linux", probe_map=None):
        with (
            _Hermetic(probe_map=probe_map),
            mock.patch("platform.system", return_value=system),
            mock.patch("lib.env._mac_model", return_value="MacBookPro18,2"),
            mock.patch("lib.bird_x.is_bird_installed", return_value=True),
            mock.patch("shutil.which", side_effect=lambda name: (
                "/mock/agentcookie" if name == "agentcookie" and present else None
            )),
            mock.patch("lib.agentcookie.read_x_cookies") as cookies,
            mock.patch("subprocess.run") as run,
        ):
            record = doctor._x_record(dict(config or {}))
        cookies.assert_not_called()
        run.assert_not_called()
        return record

    def test_present_unadmitted_sidecar_has_could_be_on_hint(self):
        record = self._record()
        self.assertEqual(doctor.AUDIT_COULD_BE_ON, doctor.audit_state("x", record))
        self.assertIsNone(record["active_backend"])
        self.assertIn("agentcookie", record["note"])
        self.assertIn("AGENTCOOKIE=on", record["fix"])
        line = doctor._audit_source_line("x", record, doctor.AUDIT_COULD_BE_ON)
        self.assertIn("AGENTCOOKIE=on", line)

    def test_refusal_never_offers_sidecar_opt_in(self):
        for config in (
            {"BROWSER_CONSENT": "false"},
            {"BROWSER_CONSENT": "unknown"},
            {"FROM_BROWSER": "off"},
            {"AGENTCOOKIE": "off"},
        ):
            with self.subTest(config=config):
                record = self._record(config)
                self.assertNotIn("AGENTCOOKIE=on", record["fix"])

    def test_absent_binary_or_non_extra_host_has_no_sidecar_hint(self):
        for options in ({"present": False}, {"system": "Darwin"}):
            with self.subTest(options=options):
                self.assertNotIn("AGENTCOOKIE=on", self._record(**options)["fix"])

    def test_admitted_sidecar_predicts_browser_auth_without_opt_in_hint(self):
        record = self._record({"AGENTCOOKIE": "on"}, probe_map={"node": health.OK})
        self.assertEqual("ok", record["tier"])
        self.assertIn("not verified", record["note"])
        self.assertEqual("", record["fix"])

    def test_backend_connector_and_pin_diagnoses_keep_precedence(self):
        for config, active in (
            ({"XAI_API_KEY": "dummy-xai-key"}, "xai"),
            ({"LAST30DAYS_X_HOST_LANE": "1"}, "connector"),
            ({"LAST30DAYS_X_BACKEND": "xurl"}, None),
            ({"LAST30DAYS_HOST": "grok-bot", "LAST30DAYS_X_BACKEND": "bird"}, None),
        ):
            with self.subTest(config=config):
                record = self._record(config)
                self.assertEqual(active, record["active_backend"])
                self.assertNotIn("AGENTCOOKIE=on", record["fix"])

    def test_broken_configured_backend_keeps_its_repair(self):
        record = self._record(
            {"AUTH_TOKEN": "dummy-auth-token", "CT0": "dummy-ct0"},
            probe_map={"node": health.BROKEN},
        )
        self.assertEqual("broken", record["status"])
        self.assertIn("node", record["fix"])
        self.assertNotIn("AGENTCOOKIE=on", record["fix"])


class LibraryDoctorLine(unittest.TestCase):
    """U5: doctor reports the local research library so the report's
    'From your library' block is explained on the health surface."""

    def test_library_reports_indexed_brief_count(self):
        with _Hermetic(), mock.patch("lib.doctor._count_saved_briefs", return_value=3):
            record = doctor.build_report({})["sources"]["library"]
        self.assertEqual("ok", record["status"])
        self.assertIn("3 saved briefs", record["note"])

    def test_library_empty_store_is_informational_ok(self):
        record = _build({})["sources"]["library"]  # count stubbed to 0
        self.assertEqual("ok", record["status"])
        self.assertIn("no saved briefs yet", record["note"])

    def test_library_without_fts5_degrades_informationally(self):
        # Inner patch overrides the _Hermetic FTS5 pin.
        with _Hermetic(), mock.patch("lib.library_index.fts5_available", return_value=False):
            record = doctor.build_report({})["sources"]["library"]
        self.assertEqual("ok", record["status"])
        self.assertIn("FTS5", record["note"])

    def test_library_scan_failure_is_informational_ok(self):
        # A glob/OS error must never fail the run - it degrades to an OK line.
        with _Hermetic(), mock.patch(
            "lib.doctor._count_saved_briefs", side_effect=OSError("permission denied")
        ):
            record = doctor.build_report({})["sources"]["library"]
        self.assertEqual("ok", record["status"])
        self.assertIn("local research library", record["note"])

    def test_library_line_present_in_text_render(self):
        text = doctor.render_text(_build({}))
        self.assertTrue(
            any("library" in l for l in text.splitlines()),
            "doctor text output must carry a library line",
        )


class JsonShape(unittest.TestCase):
    """Scenario 2: documented per-source shape for every registered source."""

    def setUp(self):
        self.report = _build(dict(FAKE_SECRETS))

    def test_every_registered_source_present(self):
        self.assertEqual(set(doctor.SOURCE_ORDER), set(self.report["sources"].keys()))

    def test_per_source_record_shape(self):
        for name, record in self.report["sources"].items():
            for key in ("tier", "status", "backends", "mode", "active_backend", "fix", "requires"):
                self.assertIn(key, record, f"{name} missing {key}")
            self.assertIn(record["tier"], VALID_TIERS, name)
            self.assertIn(record["status"], VALID_STATUSES, name)

    def test_tier_status_rollup_rows(self):
        for name, record in self.report["sources"].items():
            self.assertEqual(
                TIER_BY_STATUS[record["status"]], record["tier"],
                f"{name}: status {record['status']} must roll up to "
                f"{TIER_BY_STATUS[record['status']]}",
            )

    def test_chained_sources_expose_backends_and_mode(self):
        for name in ("x", "youtube", "web"):
            record = self.report["sources"][name]
            self.assertEqual("alternative", record["mode"], name)
            self.assertIsInstance(record["backends"], list, name)
            self.assertTrue(record["backends"], name)
        self.assertEqual("conditional", self.report["sources"]["reddit"]["mode"])
        self.assertIsInstance(self.report["sources"]["reddit"]["backends"], list)

    def test_single_backend_sources_have_single_mode(self):
        for name in ("hackernews", "polymarket", "github", "bluesky"):
            record = self.report["sources"][name]
            self.assertEqual("single", record["mode"], name)
            self.assertIsNone(record["backends"], name)

    def test_conditional_reddit_never_picks_a_winner(self):
        record = self.report["sources"]["reddit"]
        self.assertIsNone(record["active_backend"])
        # Conditional wording is U2's, verbatim.
        with _Hermetic():
            expected = backends.resolve("reddit", dict(FAKE_SECRETS)).conditional
        self.assertEqual(expected, record["note"])

    def test_web_pin_has_env_and_flag(self):
        record = self.report["sources"]["web"]
        self.assertEqual("LAST30DAYS_WEB_BACKEND", record["pin_var"])
        self.assertEqual("--web-backend", record["pin_flag"])

    def test_chained_ok_source_predicts_will_use(self):
        record = self.report["sources"]["web"]
        self.assertEqual("ok", record["tier"])
        self.assertEqual("brave", record["active_backend"])
        self.assertIn("will use: brave", record["note"])

    def test_top_level_block(self):
        for key in ("engine_version", "config", "setup", "permissions", "sources"):
            self.assertIn(key, self.report)
        self.assertIsInstance(self.report["engine_version"], str)
        self.assertTrue(self.report["engine_version"])
        setup = self.report["setup"]
        self.assertIsInstance(setup["setup_complete"], bool)
        for name, present in setup["keys_present"].items():
            self.assertIsInstance(present, bool, name)
        self.assertIn("status", self.report["permissions"])

    def test_json_renderer_round_trips(self):
        payload = json.loads(doctor.render_json(self.report))
        self.assertEqual(set(doctor.SOURCE_ORDER), set(payload["sources"].keys()))


class ProbeFailureIsolation(unittest.TestCase):
    """Scenario 3: one bad probe cannot blank the report."""

    def test_timeout_probe_maps_to_timeout_status_error_tier(self):
        report = _build({}, probe_map={"yt-dlp": health.TIMEOUT})
        record = report["sources"]["youtube"]
        self.assertEqual("timeout", record["status"])
        self.assertEqual("error", record["tier"])
        self.assertTrue(record["fix"])
        # Everything else still renders.
        self.assertEqual("ok", report["sources"]["reddit"]["tier"])
        self.assertEqual("ok", report["sources"]["hackernews"]["tier"])

    def test_broken_probe_maps_to_broken(self):
        report = _build({}, probe_map={"yt-dlp": health.BROKEN})
        record = report["sources"]["youtube"]
        self.assertEqual("broken", record["status"])
        self.assertEqual("error", record["tier"])

    def test_chained_failure_requires_names_the_failed_backend(self):
        """F4: chain[0] merely MISSING while a later backend is BROKEN ->
        the record's requires is the BROKEN backend's (mirroring how the
        OK/WARN branches use the active finding), never chain[0]'s."""
        config = {
            "AUTH_TOKEN": "dummy-auth-token-secret-000",
            "CT0": "dummy-ct0-secret-000",
        }
        with _Hermetic(probe_map={"node": health.BROKEN}), \
             mock.patch("lib.bird_x.is_bird_installed", return_value=True):
            report = doctor.build_report(dict(config))
        record = report["sources"]["x"]
        self.assertEqual("broken", record["status"])
        self.assertEqual("error", record["tier"])
        by_name = {b["name"]: b for b in record["backends"]}
        # chain[0] (xai) is merely unconfigured; bird is the broken one.
        self.assertEqual("missing", by_name["xai"]["status"])
        self.assertEqual("broken", by_name["bird"]["status"])
        self.assertEqual(by_name["bird"]["requires"], record["requires"])
        self.assertNotEqual(by_name["xai"]["requires"], record["requires"])

    def test_source_exception_is_isolated(self):
        real_resolve = backends.resolve

        def exploding(source, config, pin=None):
            if source == "x":
                raise RuntimeError("probe blew up")
            return real_resolve(source, config, pin)

        with _Hermetic(), mock.patch("lib.backends.resolve", exploding):
            report = doctor.build_report({})
        record = report["sources"]["x"]
        self.assertEqual("error", record["status"])
        self.assertEqual("error", record["tier"])
        self.assertIn("RuntimeError", record["detail"])
        # The rest of the report survives.
        self.assertEqual("ok", report["sources"]["reddit"]["tier"])
        self.assertEqual(set(doctor.SOURCE_ORDER), set(report["sources"].keys()))
        # And the whole report still renders as text and JSON.
        self.assertTrue(doctor.render_text(report))
        json.loads(doctor.render_json(report))


class NoSecretsInvariant(unittest.TestCase):
    """Scenario 4: seeded fake credentials never appear in any output."""

    def test_no_secret_values_in_text_or_json(self):
        report = _build(dict(FAKE_SECRETS))
        text = doctor.render_text(report)
        raw_json = doctor.render_json(report)
        for var, secret in FAKE_SECRETS.items():
            if var == "BSKY_HANDLE":
                continue  # a handle is an identifier, not a credential
            self.assertNotIn(secret, text, var)
            self.assertNotIn(secret, raw_json, var)

    def test_keys_present_are_booleans(self):
        report = _build(dict(FAKE_SECRETS))
        for name, value in report["setup"]["keys_present"].items():
            self.assertIsInstance(value, bool, name)


class TopicWordDispatch(unittest.TestCase):
    """Scenario 5: `doctor` dispatches exactly like `setup` (exact match only)."""

    def test_doctor_topic_triggers_report(self):
        with mock.patch("lib.doctor.run", return_value=0) as run, \
             mock.patch.object(cli.env, "get_config", return_value={}), \
             mock.patch.object(sys, "argv", ["last30days.py", "doctor"]):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                rc = cli.main()
        self.assertEqual(0, rc)
        self.assertTrue(run.called)

    def test_doctor_json_flag_passes_through(self):
        with mock.patch("lib.doctor.run", return_value=0) as run, \
             mock.patch.object(cli.env, "get_config", return_value={}), \
             mock.patch.object(sys, "argv", ["last30days.py", "doctor", "--json"]):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                rc = cli.main()
        self.assertEqual(0, rc)
        self.assertTrue(run.call_args.kwargs.get("emit_json"))

    def test_doctor_emit_json_also_works(self):
        rc, out = _run_cli_doctor(["doctor", "--emit=json"], {})
        self.assertEqual(0, rc)
        payload = json.loads(out)
        self.assertIn("sources", payload)

    def test_multiword_topic_containing_doctor_is_research_not_report(self):
        # Same collision rule as setup: exact single-word match only. A real
        # research topic goes down the research path (sentinel raised there).
        with mock.patch("lib.doctor.run", side_effect=AssertionError("doctor must not run")), \
             mock.patch.object(cli.env, "get_config", return_value={}), \
             mock.patch.object(
                 cli.pipeline, "diagnose", side_effect=RuntimeError("research path reached")
             ), \
             mock.patch.object(sys, "argv", ["last30days.py", "doctor", "who", "reviews"]):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                with self.assertRaises(RuntimeError):
                    cli.main()

    def test_json_flag_rejected_for_research_topics(self):
        with mock.patch.object(
            cli.env, "get_config", side_effect=AssertionError("config should not load")
        ), mock.patch.object(sys, "argv", ["last30days.py", "some", "topic", "--json"]):
            stderr = io.StringIO()
            with redirect_stderr(stderr), self.assertRaises(SystemExit) as exc:
                cli.main()
        self.assertEqual(2, exc.exception.code)
        self.assertIn("--json", stderr.getvalue())


class IncludeSourcesTokenParsing(unittest.TestCase):
    """Opt-in gates match whole INCLUDE_SOURCES tokens, never substrings."""

    def test_substring_token_does_not_enable_linkedin(self):
        report = _build({
            "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
            "INCLUDE_SOURCES": "notlinkedincorp",
        })
        record = report["sources"]["linkedin"]
        self.assertEqual("opt-in", record["status"])
        self.assertEqual("off", record["tier"])

    def test_exact_token_enables_linkedin(self):
        report = _build({
            "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
            "INCLUDE_SOURCES": "linkedin",
        })
        record = report["sources"]["linkedin"]
        self.assertEqual("ok", record["status"])
        self.assertEqual("ok", record["tier"])


class YoutubeTranscriptionNote(unittest.TestCase):
    """The caption-free transcription module is not called by any source yet,
    so doctor must not prescribe a GROQ_API_KEY/OPENAI_API_KEY for it: the key
    would change nothing. A healthy yt-dlp YouTube record carries no
    transcription note and no fix."""

    def setUp(self):
        self.report = _build({}, probe_map={"yt-dlp": health.OK})

    def test_ok_record_prescribes_no_transcription_key(self):
        record = self.report["sources"]["youtube"]
        self.assertEqual("ok", record["tier"])
        self.assertEqual("ok", record["status"])
        self.assertNotIn("caption-free", (record.get("note") or "").lower())
        self.assertNotIn("GROQ_API_KEY", record.get("fix") or "")
        self.assertNotIn("GROQ_API_KEY", doctor.render_text(self.report))

    def test_no_paid_comment_prescription_when_ytdlp_is_installed(self):
        # yt-dlp fetches comment text free. With it installed, doctor must NOT
        # tell the user to buy a ScrapeCreators key for comments, which would
        # be selling a fix for a problem they do not have.
        note = (self.report["sources"]["youtube"].get("note") or "").lower()
        self.assertNotIn("comment text needs", note)
        self.assertNotIn("scrapecreators", note)


class YoutubeCommentsFixLine(unittest.TestCase):
    """Greptile P2: when only the comment-text caveat fires (transcription key
    present), the record still carries an actionable fix line."""

    def test_no_comment_caveat_when_ytdlp_present(self):
        """yt-dlp installed -> comments are free -> nothing to prescribe."""
        record = _build(
            {"GROQ_API_KEY": "dummy-groq-secret-000"},
            probe_map={"yt-dlp": health.OK},
        )["sources"]["youtube"]
        self.assertEqual("ok", record["status"])
        note = record["note"].lower()
        self.assertNotIn("comment text needs", note)

    def test_no_comment_setup_when_comments_opted_out(self):
        """yt-dlp installed and EXCLUDE_SOURCES=youtube_comments -> the user
        turned comments off on purpose, so there is nothing to set up: no
        comment caveat and no signup fix."""
        record = _build(
            {"EXCLUDE_SOURCES": "youtube_comments"},
            probe_map={"yt-dlp": health.OK},
        )["sources"]["youtube"]
        self.assertEqual("ok", record["status"])
        self.assertNotIn("comment text needs", (record.get("note") or "").lower())
        self.assertFalse(record.get("fix"), "an explicit opt-out needs no fix")

    def test_comment_caveat_fires_when_ytdlp_absent_but_sc_backs_youtube(self):
        """No yt-dlp, but an SC key keeps YouTube itself alive. Comments then
        still need the youtube_comments opt-in, so the caveat must surface —
        and must name yt-dlp as the free way out, not only the paid one.

        (With neither yt-dlp nor a key, YouTube has no backend at all and the
        record short-circuits to 'no backend configured' — no video, no
        comments to caveat.)
        """
        record = _build(
            {
                "GROQ_API_KEY": "dummy-groq-secret-000",
                "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
            },
            probe_map={"yt-dlp": health.MISSING},
        )["sources"]["youtube"]
        note = record["note"].lower()
        self.assertIn("comment text needs", note)
        self.assertIn("yt-dlp (free)", note)
        self.assertTrue(record["fix"], "comment-text caveat must carry a fix")


class YoutubeHealthyWhenFullyConfigured(unittest.TestCase):
    """U3: with a transcription key AND comment access, the YouTube note carries
    no caveat - it is cleanly Ready."""

    def test_no_caveats_when_transcription_and_comments_available(self):
        report = _build(
            {
                "GROQ_API_KEY": "dummy-groq-secret-000",
                "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
                "INCLUDE_SOURCES": "youtube_comments",
            },
            probe_map={"yt-dlp": health.OK},
        )
        record = report["sources"]["youtube"]
        self.assertEqual("ok", record["status"])
        note = record["note"].lower()
        self.assertNotIn("caption-free", note)
        self.assertNotIn("comment text needs", note)


class NativeSearchHost(unittest.TestCase):
    """Scenario 6: native-search host with no web keys -> off, not error."""

    def test_web_maps_to_off_with_host_native_note(self):
        report = _build({"LAST30DAYS_NATIVE_SEARCH": "1"})
        record = report["sources"]["web"]
        self.assertEqual("off", record["tier"])
        self.assertEqual("unconfigured", record["status"])
        self.assertIn("host-native search", record["note"])

    def test_web_on_claudecode_host_is_native_not_degraded(self):
        # CLAUDECODE set but LAST30DAYS_NATIVE_SEARCH unset (the standalone
        # `doctor` case) -> host-native note, not "degraded/keyless".
        report = _build({"CLAUDECODE": "1"})
        record = report["sources"]["web"]
        self.assertEqual("off", record["tier"])
        self.assertEqual("unconfigured", record["status"])
        note = record["note"]
        self.assertIn("Claude Code", note)
        # Must NOT cite an env var the user never set.
        self.assertNotIn("LAST30DAYS_NATIVE_SEARCH", note)

    def test_web_native_via_real_env_var_not_just_config(self):
        # Production path: env.get_config() never puts CLAUDECODE in the config
        # dict, so the os.environ branch is the ONLY one a real Claude Code
        # session hits. Set the process env var (config has no CLAUDECODE key).
        with _Hermetic(), mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            record = doctor.build_report({})["sources"]["web"]
        self.assertEqual("off", record["tier"])
        self.assertIn("Claude Code", record["note"])
        self.assertNotIn("LAST30DAYS_NATIVE_SEARCH", record["note"])

    def test_web_stays_degraded_keyless_without_native_signal(self):
        # No CLAUDECODE, no LAST30DAYS_NATIVE_SEARCH -> genuine keyless floor.
        record = _build({})["sources"]["web"]
        self.assertEqual("warn", record["tier"])
        self.assertEqual("degraded", record["status"])
        self.assertEqual("keyless", record["active_backend"])

    def test_web_with_key_stays_ok_on_native_host(self):
        report = _build({
            "LAST30DAYS_NATIVE_SEARCH": "1",
            "EXA_API_KEY": "dummy-exa-secret-000",
        })
        record = report["sources"]["web"]
        self.assertEqual("ok", record["tier"])
        self.assertEqual("exa", record["active_backend"])


class TextReport(unittest.TestCase):
    """Grouped text rendering: four-state audit."""

    def test_groups_and_lines(self):
        report = _build({}, probe_map={"yt-dlp": health.BROKEN})
        text = doctor.render_text(report)
        self.assertIn("last30days doctor", text)
        for header in (
            "WORKING",
            "TURNED ON - UNVERIFIED",
            "NOT WORKING",
            "COULD BE ON",
        ):
            self.assertIn(header, text)
        # One line per source: glyph + source name; fix on non-ok lines.
        self.assertIn("reddit", text)
        self.assertIn("youtube", text)
        self.assertIn("reinstall yt-dlp", text)
        # Reddit renders U2's conditional wording verbatim, no single winner.
        with _Hermetic():
            conditional = backends.resolve("reddit", {}).conditional
        self.assertIn(conditional, text)

    def test_will_use_rendered_for_chained_ok_source(self):
        report = _build({"BRAVE_API_KEY": "dummy-brave-secret-000"})
        text = doctor.render_text(report)
        self.assertIn("will use: brave", text)


def _write_last_report(dir_path, *, source_status, topic="wordpress", fresh=True):
    """Write a minimal last-report.json the run-evidence loader can read."""
    ts = datetime.datetime.now(datetime.timezone.utc)
    if not fresh:
        ts = ts - datetime.timedelta(
            seconds=doctor.DEFAULT_REPORT_CACHE_TTL_SECONDS + 600
        )
    iso = ts.isoformat()
    payload = {
        "schema": doctor.REPORT_CACHE_SCHEMA_VERSION,
        "timestamp": iso,
        "topic": topic,
        "reports": [
            {
                "entity": "",
                "report": {
                    "generated_at": iso,
                    "source_status": {
                        src: {
                            "source": src,
                            "state": st.get("state"),
                            "items_returned": st.get("items_returned", 0),
                            "detail": st.get("detail"),
                            "at": iso,
                            "fix_hint": st.get("fix_hint"),
                        }
                        for src, st in source_status.items()
                    },
                },
            }
        ],
    }
    path = Path(dir_path) / doctor.REPORT_CACHE_FILENAME
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class RunEvidenceOverlay(unittest.TestCase):
    """U1: build_report overlays last-report.json per-source outcomes."""

    def _build_with_evidence(self, source_status, fresh=True):
        tmp = tempfile.mkdtemp()
        path = _write_last_report(tmp, source_status=source_status, fresh=fresh)
        with _Hermetic(), mock.patch(
            "lib.doctor._last_report_path", return_value=path
        ):
            return doctor.build_report({})

    def test_failed_source_outcome_overlaid(self):
        report = self._build_with_evidence(
            {
                "youtube": {"state": "error", "items_returned": 0, "detail": "HTTP 500"},
                "reddit": {"state": "ok", "items_returned": 13},
            }
        )
        yt = report["sources"]["youtube"]["run_outcome"]
        self.assertIsNotNone(yt)
        self.assertEqual("error", yt["state"])
        self.assertIn("HTTP 500", yt["detail"])
        self.assertEqual(
            13, report["sources"]["reddit"]["run_outcome"]["items_returned"]
        )
        self.assertTrue(report["run_evidence"]["fresh"])
        self.assertTrue(report["run_evidence"]["present"])

    def test_no_cache_yields_no_outcomes(self):
        with _Hermetic():  # _last_report_path -> None
            report = doctor.build_report({})
        self.assertIsNone(report["sources"]["reddit"]["run_outcome"])
        self.assertFalse(report["run_evidence"]["present"])

    def test_corrupt_cache_treated_as_absent(self):
        tmp = tempfile.mkdtemp()
        path = Path(tmp) / doctor.REPORT_CACHE_FILENAME
        path.write_text("{not valid json", encoding="utf-8")
        with _Hermetic(), mock.patch(
            "lib.doctor._last_report_path", return_value=path
        ):
            report = doctor.build_report({})
        self.assertIsNone(report["sources"]["reddit"]["run_outcome"])
        self.assertFalse(report["run_evidence"]["present"])

    def test_stale_cache_present_but_not_overlaid(self):
        report = self._build_with_evidence(
            {"youtube": {"state": "error", "items_returned": 0}}, fresh=False
        )
        # Present but not fresh: overlay withheld from plain doctor (R4),
        # while --postmortem (U4) can still read it by age.
        self.assertIsNone(report["sources"]["youtube"]["run_outcome"])
        self.assertTrue(report["run_evidence"]["present"])
        self.assertFalse(report["run_evidence"]["fresh"])


class FourStateAudit(unittest.TestCase):
    """U2: audit_state derivation + grouped render."""

    def test_keyless_ok_no_evidence_is_working(self):
        rec = {"tier": "ok", "status": "ok"}
        self.assertEqual(doctor.AUDIT_WORKING, doctor.audit_state("hackernews", rec))

    def test_reddit_is_not_keyless_always_on(self):
        # Every anonymous Reddit route closed; the floor rides third-party
        # search and an archive, so Reddit needs run or probe evidence.
        self.assertNotIn("reddit", doctor.KEYLESS_ALWAYS_ON)
        rec = {"tier": "ok", "status": "ok"}
        self.assertEqual(doctor.AUDIT_UNVERIFIED, doctor.audit_state("reddit", rec))

    def test_configured_ok_no_evidence_is_unverified(self):
        rec = {"tier": "ok", "status": "ok"}
        self.assertEqual(doctor.AUDIT_UNVERIFIED, doctor.audit_state("tiktok", rec))

    def test_fresh_run_items_is_working(self):
        rec = {"tier": "ok", "status": "ok"}
        ro = {"state": "ok", "items_returned": 13}
        self.assertEqual(doctor.AUDIT_WORKING, doctor.audit_state("tiktok", rec, ro))

    def test_fresh_run_error_is_not_working(self):
        rec = {"tier": "ok", "status": "ok"}
        ro = {"state": "error", "items_returned": 0, "detail": "HTTP 500"}
        self.assertEqual(
            doctor.AUDIT_NOT_WORKING, doctor.audit_state("youtube", rec, ro)
        )

    def test_fresh_run_partial_is_unverified(self):
        rec = {"tier": "ok", "status": "ok"}
        ro = {"state": "partial", "items_returned": 8, "detail": "HTTP 400"}
        self.assertEqual(
            doctor.AUDIT_UNVERIFIED, doctor.audit_state("instagram", rec, ro)
        )

    def test_off_tier_is_could_be_on(self):
        rec = {"tier": "off", "status": "opt-in"}
        self.assertEqual(
            doctor.AUDIT_COULD_BE_ON, doctor.audit_state("threads", rec)
        )

    def test_probe_result_decides_when_no_run(self):
        rec = {"tier": "ok", "status": "ok"}
        self.assertEqual(
            doctor.AUDIT_WORKING, doctor.audit_state("tiktok", rec, None, {"ok": True})
        )
        self.assertEqual(
            doctor.AUDIT_NOT_WORKING,
            doctor.audit_state("tiktok", rec, None, {"ok": False}),
        )

    def test_transient_probe_failure_is_unverified_not_broken(self):
        # A source that rate-limited the probe is unknown, not down. Calling it
        # NOT WORKING sends people debugging a source that serves fine.
        rec = {"tier": "ok", "status": "ok"}
        self.assertEqual(
            doctor.AUDIT_UNVERIFIED,
            doctor.audit_state(
                "reddit", rec, None, {"ok": False, "transient": True}
            ),
        )

    def test_render_json_keeps_legacy_keys_and_adds_audit(self):
        report = _build({})
        for name, rec in report["sources"].items():
            self.assertIn("tier", rec, name)
            self.assertIn("status", rec, name)
            self.assertIn("audit_state", rec, name)
        self.assertEqual("config", report["mode"])
        blob = json.loads(doctor.render_json(report))
        self.assertIn("mode", blob)
        self.assertIn("audit_state", blob["sources"]["github"])

    def test_every_source_its_own_line(self):
        text = doctor.render_text(_build({}))
        self.assertRegex(text, r"[●◐✕○] github")

    def test_working_line_shows_item_count(self):
        tmp = tempfile.mkdtemp()
        path = _write_last_report(
            tmp, source_status={"reddit": {"state": "ok", "items_returned": 13}}
        )
        with _Hermetic(), mock.patch(
            "lib.doctor._last_report_path", return_value=path
        ):
            text = doctor.render_text(doctor.build_report({}))
        self.assertIn("13 items last run", text)


class JsonContract(unittest.TestCase):
    """U9: doctor --json is additive; --cached serves the new audit shape."""

    LEGACY_RECORD_KEYS = {
        "tier", "status", "mode", "backends", "active_backend", "fix",
        "requires", "note", "detail", "pin_var", "pin_flag", "pinned",
    }

    def test_legacy_record_keys_preserved(self):
        blob = json.loads(doctor.render_json(_build({})))
        rec = blob["sources"]["reddit"]
        for key in self.LEGACY_RECORD_KEYS:
            self.assertIn(key, rec, key)
        self.assertIn("audit_state", rec)  # additive
        self.assertIn("mode", blob)  # top-level additive

    def test_new_keys_additive(self):
        blob = json.loads(
            doctor.render_json(
                _build(
                    {"SCRAPECREATORS_API_KEY": "dummy-sc-secret-000"},
                    probe_map={"yt-dlp": health.OK},
                )
            )
        )
        yt = blob["sources"]["youtube"]
        self.assertIn("cli", yt)
        self.assertIn("backups", yt)
        self.assertIn("comments", yt)

    def test_cached_roundtrip_serves_audit_shape(self):
        tmp = Path(tempfile.mkdtemp()) / "doctor-cache.json"
        with _Hermetic(), mock.patch("lib.doctor.cache_path", return_value=tmp):
            report = doctor.build_report({})
            report["generated_at"] = datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat()
            report["from_cache"] = False
            self.assertTrue(doctor._write_cache(report, {}))
            served = doctor.read_cached_report({})
        self.assertIsNotNone(served)
        self.assertIn("audit_state", served["sources"]["reddit"])
        self.assertIn("WORKING", doctor.render_text(served))

    def test_cached_denial_invalidated_by_browser_gate_changes(self):
        tmp = Path(tempfile.mkdtemp()) / "doctor-cache.json"
        config = {
            "FROM_BROWSER": "edge",
            "BROWSER_CONSENT": "true",
            "LAST30DAYS_X_COOKIE_ACCESS_DENIED": "edge",
        }
        with _Hermetic(), mock.patch("lib.doctor.cache_path", return_value=tmp):
            report = doctor.build_report(config)
            report["generated_at"] = datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat()
            self.assertTrue(doctor._write_cache(report, config))
            self.assertIsNotNone(doctor.read_cached_report(config))
            self.assertIsNone(doctor.read_cached_report({**config, "BROWSER_CONSENT": "false"}))
            self.assertIsNone(doctor.read_cached_report({**config, "FROM_BROWSER": "off"}))

    def test_sidecar_opt_in_invalidates_cached_advice(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "doctor-cache.json"
            with _Hermetic(), mock.patch("lib.doctor.cache_path", return_value=path):
                report = doctor.build_report({})
                self.assertTrue(doctor._write_cache(report, {}))
                self.assertIsNotNone(doctor.read_cached_report({}))
                self.assertIsNone(doctor.read_cached_report({"AGENTCOOKIE": "on"}))
                self.assertTrue(doctor._write_cache(report, {"AGENTCOOKIE": "on"}))
                self.assertIsNone(doctor.read_cached_report({"AGENTCOOKIE": "off"}))

    def test_sidecar_environment_fallback_invalidates_cached_advice(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "doctor-cache.json"
            with _Hermetic(), mock.patch("lib.doctor.cache_path", return_value=path):
                report = doctor.build_report({})
                with mock.patch.dict(os.environ, {"AGENTCOOKIE": "off"}):
                    self.assertTrue(doctor._write_cache(report, {}))
                with mock.patch.dict(os.environ, {"AGENTCOOKIE": "on"}):
                    self.assertTrue(doctor.read_cached_report({}) is None)
                    self.assertTrue(doctor._write_cache(report, {}))
                with mock.patch.dict(os.environ, {"AGENTCOOKIE": "off"}):
                    self.assertTrue(doctor.read_cached_report({}) is None)
                    self.assertIsNotNone(doctor.read_cached_report({"AGENTCOOKIE": "on"}))


class LiveProbe(unittest.TestCase):
    """U5: bounded live probe (--probe / no-fresh-run auto-fallback)."""

    def test_probeable_excludes_credit_gated(self):
        probeable = set(doctor._probeable_sources())
        for gated in ("x", "tiktok", "instagram", "threads", "linkedin"):
            self.assertNotIn(gated, probeable, gated)
        # free HTTP + keyless CLI sources ARE probeable
        for free in ("reddit", "hackernews", "polymarket", "github", "youtube"):
            self.assertIn(free, probeable, free)

    def test_probe_source_http_reachable(self):
        with mock.patch("lib.doctor._http_ok", return_value=(True, "HTTP 200")):
            res = doctor._probe_source("hackernews", {}, 5)
        self.assertTrue(res["ok"])
        self.assertTrue(res["probed"])

    def test_probe_source_credit_gated_returns_none(self):
        self.assertIsNone(doctor._probe_source("tiktok", {}, 5))

    def test_reddit_probe_targets_the_endpoint_the_engine_uses(self):
        # Probing a hand-copied URL certified endpoints the engine had already
        # abandoned (hot.json, the retired feed, then the anonymous site
        # search). The probe asks the floor the lane asks: Brave, then Arctic.
        url = doctor._HTTP_PROBE_URLS["reddit"]
        self.assertEqual(reddit_health.brave_probe_url(), url)
        self.assertTrue(url.startswith("https://search.brave.com/search?"))
        self.assertIn("site%3Areddit.com", url)
        self.assertNotIn("reddit.com/svc", url)
        follow = doctor._PROBE_FOLLOW_UPS["reddit"]
        self.assertEqual("arctic", follow[0][0])
        self.assertIn("/api/posts/ids?ids=", follow[0][2])

    BRAVE_PAGE = (Path(__file__).resolve().parent.parent / "fixtures" / "brave_reddit_serp.html")

    def _probe_reddit_with_bodies(self, *bodies):
        answers = [(200, body.encode("utf-8"), None) for body in bodies]
        with mock.patch("lib.bounded_get.get", side_effect=answers) as get:
            return doctor._probe_source("reddit", {}, 5), get

    def test_reddit_probe_brave_results_and_arctic_answer_passes(self):
        res, get = self._probe_reddit_with_bodies(self.BRAVE_PAGE.read_text(), '{"data": []}')
        self.assertTrue(res["ok"])
        self.assertEqual("Brave HTTP 200; Arctic Shift HTTP 200", res["detail"])
        self.assertEqual(2, get.call_count)
        # A pass is fresh evidence: both paths read ok in the health cache.
        entries = reddit_health.entries()
        self.assertEqual("ok", entries["brave"]["state"])
        self.assertEqual("ok", entries["arctic"]["state"])

    def test_reddit_probe_brave_page_without_results_is_blocked(self):
        # A 200 challenge page is the failure the lane hits: status alone
        # would report a refused floor as working. Arctic is not asked.
        res, get = self._probe_reddit_with_bodies("<html><title>Captcha</title></html>")
        self.assertFalse(res["ok"])
        self.assertIn("HTTP 200", res["detail"])
        self.assertIn("blocked", res["detail"])
        self.assertFalse(res.get("transient", False))
        self.assertEqual(2, get.call_count)

    def test_reddit_probe_arctic_failure_fails_the_floor(self):
        res, _get = self._probe_reddit_with_bodies(self.BRAVE_PAGE.read_text(), "<html>down</html>")
        self.assertFalse(res["ok"])
        self.assertTrue(res["detail"].startswith("Arctic Shift: HTTP 200 but blocked"))

    def test_reddit_probe_never_reads_a_cookie(self):
        with mock.patch("lib.env.extract_browser_credentials") as creds, \
             mock.patch("lib.cookie_extract.extract_cookies") as cookies, \
             mock.patch("lib.cookie_extract.extract_cookies_with_source") as sourced:
            self._probe_reddit_with_bodies(self.BRAVE_PAGE.read_text(), '{"data": []}')
        creds.assert_not_called()
        cookies.assert_not_called()
        sourced.assert_not_called()

    def _probe_reddit_with_status(self, code):
        error = urllib.error.HTTPError(
            doctor._HTTP_PROBE_URLS["reddit"], code, "Blocked", {}, None
        )
        with (
            mock.patch("lib.bounded_get.get", return_value=(code, None, error)),
            # 429 buys a retry; don't pay the real backoff in the suite.
            mock.patch("lib.doctor.time.sleep"),
        ):
            return doctor._probe_source("reddit", {}, 5)

    def test_reddit_probe_403_is_not_reachable(self):
        res = self._probe_reddit_with_status(403)
        self.assertFalse(res["ok"])
        self.assertIn("403", res["detail"])

    def test_reddit_probe_429_is_not_reachable(self):
        res = self._probe_reddit_with_status(429)
        self.assertFalse(res["ok"])
        self.assertIn("429", res["detail"])

    def test_reddit_probe_429_is_retried_once(self):
        # A single keyless probe draws a 429 during a burst while the lane —
        # which retries with backoff — serves the same query fine. Give the
        # probe that same second chance before it accuses a working source.
        with (
            mock.patch(
                "lib.doctor._http_ok", return_value=(False, "HTTP 429")
            ) as http_ok,
            mock.patch("lib.doctor.time.sleep") as sleep,
        ):
            res = doctor._probe_source("reddit", {}, 5)
        self.assertEqual(2, http_ok.call_count)
        sleep.assert_called_once_with(doctor._PROBE_RETRY_DELAY_SECONDS)
        self.assertTrue(res["transient"])
        self.assertIn("429", res["detail"])

    def test_reddit_probe_429_then_ok_is_reachable(self):
        # The retry is the whole point: a probe that lands on the second
        # attempt reports plain success, with no transient residue.
        with (
            mock.patch(
                "lib.doctor._http_ok",
                side_effect=[(False, "HTTP 429"), (True, "HTTP 200"), (True, "HTTP 200")],
            ),
            mock.patch("lib.doctor.time.sleep"),
        ):
            res = doctor._probe_source("reddit", {}, 5)
        self.assertTrue(res["ok"])
        self.assertNotIn("transient", res)

    def test_reddit_archive_requires_checked_success(self):
        for code in (400, 404, 422):
            with mock.patch("lib.doctor._probe_url", side_effect=[
                {"ok": False, "detail": "HTTP 403", "probed": True},
                {"ok": True, "detail": f"HTTP {code}", "probed": True},
            ]):
                result = doctor._probe_source("reddit", {}, 5)
            self.assertFalse(result.get("partial", False))
        with mock.patch("lib.doctor._probe_url", side_effect=[
            {"ok": False, "detail": "HTTP 403", "probed": True},
            {"ok": True, "detail": "HTTP 200", "probed": True},
        ]):
            result = doctor._probe_source("reddit", {}, 5)
        self.assertTrue(result["partial"])
        self.assertEqual(doctor.AUDIT_UNVERIFIED,
                         doctor.audit_state("reddit", {"tier": doctor.TIER_OK}, probe_result=result))

    def test_reddit_probe_403_is_not_retried(self):
        # 403 is the standing keyless block, not a burst. Retrying it only
        # doubles the wait before reporting a real outage.
        with (
            mock.patch(
                "lib.doctor._http_ok", return_value=(False, "HTTP 403")
            ) as http_ok,
            mock.patch("lib.doctor.time.sleep") as sleep,
        ):
            res = doctor._probe_source("reddit", {}, 5)
        self.assertEqual(2, http_ok.call_count)
        sleep.assert_not_called()
        self.assertFalse(res.get("transient", False))

    def test_transient_retry_is_per_source(self):
        # Like the blocked-status carve-out above, the retry is scoped to the
        # source that actually rate-limits us.
        with (
            mock.patch(
                "lib.doctor._http_ok", return_value=(False, "HTTP 429")
            ) as http_ok,
            mock.patch("lib.doctor.time.sleep") as sleep,
        ):
            res = doctor._probe_source("hackernews", {}, 5)
        self.assertEqual(1, http_ok.call_count)
        sleep.assert_not_called()
        self.assertFalse(res.get("transient", False))

    def test_non_reddit_probe_keeps_4xx_as_reachable(self):
        # The blocked-status carve-out is per-source: a 4xx elsewhere still
        # means the endpoint responded.
        error = urllib.error.HTTPError(
            doctor._HTTP_PROBE_URLS["github"], 403, "Forbidden", {}, None
        )
        with mock.patch("lib.bounded_get.get", return_value=(403, None, error)):
            res = doctor._probe_source("github", {}, 5)
        self.assertTrue(res["ok"])

    def test_reddit_probe_sends_the_engine_user_agent(self):
        # Probing with a different UA measures the User-Agent, not the endpoint.
        seen = {}

        def capture(req, **kwargs):
            seen.setdefault("ua", req.get_header("User-agent"))
            seen.setdefault("accept", req.get_header("Accept"))
            return 500, None, urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)

        with mock.patch("lib.bounded_get.get", capture):
            doctor._probe_source("reddit", {}, 5)
        self.assertEqual(http.BROWSER_USER_AGENT, seen["ua"])
        self.assertIn("text/html", seen["accept"])

    def test_probe_failure_is_isolated(self):
        def flaky(name, config, timeout):
            if name == "reddit":
                raise RuntimeError("boom")
            return {"ok": True, "probed": True}

        with mock.patch("lib.doctor._probe_source", flaky):
            results = doctor._probe_sources({}, timeout=5)
        self.assertFalse(results["reddit"]["ok"])  # isolated failure
        self.assertIn("boom", results["reddit"]["detail"])
        self.assertTrue(results["hackernews"]["ok"])  # others unaffected

    def test_zero_probe_budget_starts_no_transport(self):
        with mock.patch("lib.bounded_get.get") as transport:
            results = doctor._probe_sources({}, timeout=0)
        transport.assert_not_called()
        self.assertTrue(results)
        self.assertTrue(all("deadline" in r["detail"] for r in results.values()))

    def test_probe_result_flips_unverified_to_working(self):
        rec = {"tier": "ok", "status": "ok", "audit_state": doctor.AUDIT_UNVERIFIED}
        report = {"sources": {"hackernews": rec}}
        doctor._apply_probe(report, {"hackernews": {"ok": True, "probed": True}})
        self.assertEqual(doctor.AUDIT_WORKING, rec["audit_state"])
        self.assertTrue(rec["probe"]["ok"])

    def test_auto_probe_fires_when_no_fresh_run(self):
        canned = {"hackernews": {"ok": True, "detail": "HTTP 200", "probed": True}}
        with _Hermetic(), mock.patch(
            "lib.doctor._probe_sources", return_value=canned
        ) as probed:
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = doctor.run({})
        self.assertEqual(0, rc)
        probed.assert_called()  # auto-fired: no fresh run
        self.assertIn("live probe", err.getvalue())

    def test_no_auto_probe_when_fresh_run(self):
        tmp = tempfile.mkdtemp()
        path = _write_last_report(
            tmp, source_status={"reddit": {"state": "ok", "items_returned": 5}}
        )
        with _Hermetic(), mock.patch(
            "lib.doctor._last_report_path", return_value=path
        ), mock.patch("lib.doctor._probe_sources") as probed:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                doctor.run({})
        probed.assert_not_called()  # fresh run -> overlay, no probe


class Postmortem(unittest.TestCase):
    """U4: --postmortem reads the last run's per-source outcomes."""

    def _pm(self, source_status, fresh=True):
        tmp = tempfile.mkdtemp()
        path = _write_last_report(tmp, source_status=source_status, fresh=fresh)
        with _Hermetic(), mock.patch(
            "lib.doctor._last_report_path", return_value=path
        ):
            return doctor.build_postmortem({})

    def test_failed_partial_succeeded_grouping(self):
        pm = self._pm(
            {
                "youtube": {
                    "state": "error",
                    "items_returned": 0,
                    "detail": "HTTP 500",
                    "fix_hint": "retry later",
                },
                "instagram": {
                    "state": "partial",
                    "items_returned": 8,
                    "detail": "HTTP 400",
                },
                "reddit": {"state": "ok", "items_returned": 13},
            }
        )
        text = doctor.render_postmortem_text(pm)
        self.assertIn("Failed:", text)
        self.assertIn("HTTP 500", text)
        self.assertIn("retry later", text)
        self.assertIn("Partial:", text)
        self.assertIn("instagram", text)
        self.assertIn("Succeeded:", text)
        self.assertIn("reddit (13)", text)

    def test_empty_state(self):
        with _Hermetic():  # _last_report_path -> None
            pm = doctor.build_postmortem({})
        self.assertFalse(pm["present"])
        self.assertIn("No saved run found", doctor.render_postmortem_text(pm))

    def test_json_mode_shape(self):
        pm = self._pm({"youtube": {"state": "error", "items_returned": 0}})
        self.assertEqual("postmortem", pm["mode"])
        self.assertIn("youtube", pm["outcomes"])

    def test_reads_stale_run_by_age(self):
        pm = self._pm(
            {"youtube": {"state": "timeout", "items_returned": 0}}, fresh=False
        )
        self.assertTrue(pm["present"])
        self.assertIn("youtube", pm["outcomes"])

    def test_cli_dispatch_exits_zero(self):
        rc, out = _run_cli_doctor(["doctor", "--postmortem"], {})
        self.assertEqual(0, rc)
        self.assertIn("post-mortem", out)


class BackupAndCommentLanes(unittest.TestCase):
    """U7: backup + comment sub-lanes render on their parent source."""

    def test_youtube_pin_disarms_only_the_youtube_backstop(self):
        report = _build({
            "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
            "LAST30DAYS_YOUTUBE_BACKEND": "yt-dlp",
        })
        self.assertTrue(report["sources"]["reddit"]["backups"][0]["armed"])
        self.assertFalse(report["sources"]["youtube"]["backups"][0]["armed"])

    def test_backups_armed_with_sc_key(self):
        report = _build({"SCRAPECREATORS_API_KEY": "dummy-sc-secret-000"})
        self.assertTrue(report["sources"]["reddit"]["backups"][0]["armed"])
        yt_backup = report["sources"]["youtube"]["backups"][0]
        self.assertTrue(yt_backup["armed"])
        self.assertIn("rate-limited", yt_backup["note"])
        text = doctor.render_text(report)
        self.assertIn("backup: ScrapeCreators transcript/search backstop — armed", text)

    def test_reddit_backup_note_names_the_floor(self):
        report = _build({"SCRAPECREATORS_API_KEY": "dummy-sc-secret-000"})
        note = report["sources"]["reddit"]["backups"][0]["note"]
        self.assertIn("below the 5-item floor", note)

    def test_reddit_backup_note_floor_off_means_empty_only(self):
        report = _build({
            "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
            env.REDDIT_SC_MIN_ITEMS_VAR: "0",
        })
        note = report["sources"]["reddit"]["backups"][0]["note"]
        self.assertIn("returns nothing", note)

    def test_backups_off_without_sc_key(self):
        report = _build({})
        self.assertFalse(report["sources"]["reddit"]["backups"][0]["armed"])
        self.assertFalse(report["sources"]["youtube"]["backups"][0]["armed"])

    def test_youtube_comments_reflect_include_sources(self):
        on = _build(
            {
                "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
                "INCLUDE_SOURCES": "tiktok,instagram,youtube_comments",
            }
        )
        self.assertTrue(on["sources"]["youtube"]["comments"]["enabled"])
        off = _build({"SCRAPECREATORS_API_KEY": "dummy-sc-secret-000"})
        self.assertFalse(off["sources"]["youtube"]["comments"]["enabled"])

    def test_x_dual_path_note(self):
        keyed = _build({"XAI_API_KEY": "dummy-xai-secret-000"})
        note = keyed["sources"]["x"]["backups"][0]["note"]
        self.assertIn("XAI_API_KEY", note)
        self.assertTrue(keyed["sources"]["x"]["backups"][0]["armed"])

    def test_sub_lanes_in_json(self):
        report = _build({"SCRAPECREATORS_API_KEY": "dummy-sc-secret-000"})
        blob = json.loads(doctor.render_json(report))
        self.assertIn("backups", blob["sources"]["youtube"])
        self.assertIn("comments", blob["sources"]["youtube"])


@mock.patch("lib.threads.browser_installed", new=lambda: True)
class ThreadsOptIn(unittest.TestCase):
    """U6: Threads (keyless browser search) reports opt-in state honestly."""

    BROWSER = {"LAST30DAYS_THREADS_PYTHON": sys.executable}

    def test_browser_without_optin_is_could_be_on(self):
        report = _build(dict(self.BROWSER))
        rec = report["sources"]["threads"]
        self.assertEqual("opt-in", rec["status"])
        self.assertEqual(doctor.AUDIT_COULD_BE_ON, rec["audit_state"])
        self.assertIn("INCLUDE_SOURCES", rec["fix"])
        self.assertNotIn("SCRAPECREATORS", rec["requires"])

    def test_browser_with_optin_is_working_without_key(self):
        report = _build({**self.BROWSER, "INCLUDE_SOURCES": "tiktok,instagram,threads"})
        rec = report["sources"]["threads"]
        self.assertEqual("ok", rec["status"])

    def test_sc_key_preserves_existing_opt_in(self):
        rec = _build({
            "SCRAPECREATORS_API_KEY": "dummy-sc-secret-000",
            "LAST30DAYS_THREADS_BROWSER": "off",
            "INCLUDE_SOURCES": "threads",
        })["sources"]["threads"]
        self.assertEqual("ok", rec["status"])

    def test_no_browser_is_could_be_on_with_install_fix(self):
        from lib import threads as threads_mod
        with mock.patch.object(threads_mod, "browser_command", return_value=None):
            rec = _build({})["sources"]["threads"]
        self.assertEqual("unconfigured", rec["status"])
        self.assertEqual(doctor.AUDIT_COULD_BE_ON, rec["audit_state"])
        self.assertIn("playwright", rec["fix"])

    def test_tiktok_on_by_default_with_key_unchanged(self):
        # Regression: TikTok/Instagram stay on-by-default with a key (WORKING),
        # they are NOT opt-in-gated like Threads.
        report = _build({"SCRAPECREATORS_API_KEY": "dummy-sc-secret-000"})
        self.assertEqual("ok", report["sources"]["tiktok"]["status"])
        self.assertEqual("ok", report["sources"]["instagram"]["status"])


class CliHealth(unittest.TestCase):
    """U3: CLI-dependency health + techmeme/arxiv/trustpilot sources."""

    def test_new_cli_sources_present(self):
        report = _build(
            {},
            probe_map={
                "techmeme-pp-cli": health.OK,
                "arxiv-pp-cli": health.OK,
                "trustpilot-pp-cli": health.OK,
            },
        )
        for src in ("techmeme", "arxiv", "trustpilot"):
            self.assertIn(src, report["sources"], src)
            self.assertEqual("ok", report["sources"][src]["cli"]["status"], src)
        self.assertEqual("ok", report["sources"]["techmeme"]["status"])

    def test_outdated_techmeme_still_runs_and_shows_an_upgrade(self):
        install = health.pp_install_cmd("techmeme")
        detail = ("2026.9.1 (older than 2026.11.1; it still runs but reads "
                  "only Techmeme's first 10 results; upgrade to read more pages)")
        missing = _probe_dep()

        def fake(name, timeout=health.PROBE_TIMEOUT):
            if name == "techmeme-pp-cli":
                return health.DependencyProbe(
                    name=name, status=health.OK, outdated=True,
                    detail=detail, prescription=install,
                )
            return missing(name, timeout)

        with tempfile.TemporaryDirectory() as folder:
            successful_run = _write_last_report(
                folder, source_status={"techmeme": {"state": "ok", "items_returned": 10}}
            )
            for path, state, heading in (
                (None, doctor.AUDIT_UNVERIFIED, "◐ TURNED ON - UNVERIFIED:"),
                (successful_run, doctor.AUDIT_WORKING, "● WORKING:"),
            ):
                with self.subTest(state=state), _Hermetic(), mock.patch(
                    "lib.health.probe_dependency", fake
                ), mock.patch("lib.doctor._last_report_path", return_value=path):
                    report = doctor.build_report({})
                    block = next(
                        block for block in doctor.render_text(report).split("\n\n")
                        if "techmeme [CLI:" in block
                    )
                    self.assertEqual(heading, block.splitlines()[0])
                    line = next(ln for ln in block.splitlines() if "techmeme [CLI:" in ln)
                    self.assertIn("first 10 results", line)
                    self.assertIn(f"fix: {install}", line)

                    record = json.loads(doctor.render_json(report))["sources"]["techmeme"]
                    self.assertEqual(state, record["audit_state"])
                    self.assertEqual("ok", record["status"])
                    self.assertEqual("ok", record["tier"])
                    self.assertEqual("ok", record["cli"]["status"])
                    self.assertEqual(detail, record["detail"])
                    self.assertEqual(install, record["fix"])
        self.assertEqual("opt-in", _build({})["sources"]["techmeme"]["status"])

    def test_yahoo_finance_listed_with_cli_marker(self):
        report = _build({}, probe_map={"yahoo-finance-pp-cli": health.OK})
        rec = report["sources"]["yahoo_finance"]
        self.assertEqual("ok", rec["status"])
        self.assertEqual("yahoo-finance-pp-cli", rec["cli"]["name"])
        self.assertEqual("ok", rec["cli"]["status"])
        text = doctor.render_text(report)
        self.assertIn("yahoo_finance [CLI: yahoo-finance-pp-cli ✓]", text)
        self.assertIn("yahoo-finance-pp-cli — yahoo_finance", text)

    def test_patents_listed_as_a_keyless_company_lane(self):
        report = _build({})
        rec = report["sources"]["patents"]
        self.assertEqual("opt-in", rec["status"])
        self.assertEqual(
            "none (public USPTO search); activates for company topics", rec["requires"]
        )
        for expected in ("not companies", "no filings in the window", "sign-in"):
            self.assertIn(expected, rec["note"])
        self.assertIsNone(rec.get("cli"))
        self.assertEqual(set(doctor.SOURCE_ORDER), set(report["sources"]))
        self.assertLess(
            doctor.SOURCE_ORDER.index("jobs"), doctor.SOURCE_ORDER.index("patents")
        )

    def test_yahoo_finance_quiet_on_a_non_company_topic_is_not_broken(self):
        # The lane only runs for a topic that resolves to a listed company, so
        # a fresh run that recorded nothing for it is the normal case.
        tmp = tempfile.mkdtemp()
        path = _write_last_report(
            tmp, source_status={"reddit": {"state": "ok", "items_returned": 4}}
        )
        with _Hermetic(probe_map={"yahoo-finance-pp-cli": health.OK}), mock.patch(
            "lib.doctor._last_report_path", return_value=path
        ):
            report = doctor.build_report({})
        rec = report["sources"]["yahoo_finance"]
        self.assertIsNone(rec["run_outcome"])
        self.assertNotEqual(doctor.AUDIT_NOT_WORKING, rec["audit_state"])
        self.assertIn("listed company", rec["note"])
        line = next(
            ln for ln in doctor.render_text(report).splitlines()
            if "yahoo_finance [CLI" in ln
        )
        self.assertIn("no price line on other topics", line)
        self.assertNotIn("✕", line)

    def test_yahoo_finance_missing_prescribes_catalog_install(self):
        def fake(name, timeout=health.PROBE_TIMEOUT):
            prescription = (
                health.pp_install_cmd("yahoo-finance")
                if name == "yahoo-finance-pp-cli" else f"install {name}"
            )
            return health.DependencyProbe(
                name=name, status=health.MISSING,
                detail=f"{name} not found on PATH",
                prescription=prescription, owner_pkg_manager="npx",
            )

        with _Hermetic(), mock.patch("lib.health.probe_dependency", fake):
            report = doctor.build_report({})
        rec = report["sources"]["yahoo_finance"]
        # Never installed: an optional lane that is off, not a failure.
        self.assertEqual("opt-in", rec["status"])
        self.assertEqual(doctor.AUDIT_COULD_BE_ON, rec["audit_state"])
        self.assertIn(
            f"npx -y {setup_wizard.PRINTING_PRESS_NPM} install yahoo-finance --cli-only",
            rec["fix"],
        )
        text = doctor.render_text(report)
        self.assertIn("[CLI: yahoo-finance-pp-cli ✗ missing]", text)
        self.assertIn("install yahoo-finance --cli-only", text)
        blob = json.loads(doctor.render_json(report))
        self.assertEqual("missing", blob["sources"]["yahoo_finance"]["cli"]["status"])

    def test_yahoo_finance_off_path_is_not_working(self):
        def fake(name, timeout=health.PROBE_TIMEOUT):
            return health.DependencyProbe(
                name=name, status=health.MISSING, detail="installed off PATH",
                off_path=name == "yahoo-finance-pp-cli",
                prescription="add $HOME/.local/bin to PATH",
            )

        with _Hermetic(), mock.patch("lib.health.probe_dependency", fake):
            report = doctor.build_report({})
        rec = report["sources"]["yahoo_finance"]
        self.assertTrue(rec["cli"]["off_path"])
        self.assertEqual(doctor.AUDIT_NOT_WORKING, rec["audit_state"])
        self.assertIn("PATH", rec["fix"])

    def test_cli_marker_and_block_for_ytdlp(self):
        report = _build({}, probe_map={"yt-dlp": health.OK})
        self.assertEqual("ok", report["sources"]["youtube"]["cli"]["status"])
        text = doctor.render_text(report)
        self.assertIn("CLI health", text)
        self.assertIn("[CLI: yt-dlp ✓]", text)

    def test_keyless_source_has_no_cli(self):
        report = _build({})
        self.assertNotIn("cli", report["sources"]["polymarket"])
        self.assertIn("need no CLI", doctor.render_text(report))

    def test_digg_off_path_is_not_working(self):
        def fake(name, timeout=health.PROBE_TIMEOUT):
            if name == "digg-pp-cli":
                return health.DependencyProbe(
                    name=name,
                    status=health.BROKEN,
                    detail="installed off PATH",
                    off_path=True,
                    prescription="add ~/.local/bin to PATH",
                )
            return health.DependencyProbe(
                name=name, status=health.MISSING, detail="missing",
                prescription="install",
            )

        with _Hermetic(), mock.patch("lib.health.probe_dependency", fake):
            report = doctor.build_report({})
        self.assertTrue(report["sources"]["digg"]["cli"]["off_path"])
        self.assertEqual(
            doctor.AUDIT_NOT_WORKING, report["sources"]["digg"]["audit_state"]
        )

    def test_older_digg_cli_gets_the_upgrade_fix_and_stays_on(self):
        with _Hermetic(probe_map={"digg-pp-cli": health.OK}), mock.patch(
            "lib.digg.cli_searches_all_topics", return_value=False
        ):
            report = doctor.build_report({})
        rec = report["sources"]["digg"]
        # An older CLI still answers, so Digg is not reported as failing.
        self.assertEqual("ok", rec["tier"])
        self.assertNotEqual(doctor.AUDIT_NOT_WORKING, rec["audit_state"])
        self.assertIn("AI and tech", rec["note"])
        install = "npx -y @mvanhorn/printing-press-library"
        self.assertIn(install, rec["fix"])
        self.assertIn("install digg --cli-only", rec["fix"])
        digg_line = next(
            line for line in doctor.render_text(report).splitlines()
            if "digg [CLI: digg-pp-cli" in line
        )
        self.assertIn("AI and tech", digg_line)
        self.assertIn("install digg --cli-only", digg_line)

    def test_current_digg_cli_is_healthy_with_no_fix(self):
        with _Hermetic(probe_map={"digg-pp-cli": health.OK}), mock.patch(
            "lib.digg.cli_searches_all_topics", return_value=True
        ):
            report = doctor.build_report({})
        rec = report["sources"]["digg"]
        self.assertEqual("ok", rec["status"])
        self.assertEqual("", rec["fix"])
        self.assertEqual("", rec["note"])

    def test_digg_cli_whose_help_could_not_be_read_gets_no_upgrade_fix(self):
        with _Hermetic(probe_map={"digg-pp-cli": health.OK}), mock.patch(
            "lib.digg.cli_searches_all_topics", return_value=None
        ):
            report = doctor.build_report({})
        rec = report["sources"]["digg"]
        self.assertEqual("ok", rec["status"])
        self.assertEqual("", rec["fix"])
        self.assertEqual("", rec["note"])

    def test_digg_cli_that_is_not_installed_is_not_asked_for_its_help_text(self):
        with _Hermetic(), mock.patch(
            "lib.digg.cli_searches_all_topics",
            side_effect=AssertionError("asked a missing CLI for its help text"),
        ):
            report = doctor.build_report({})
        self.assertEqual("opt-in", report["sources"]["digg"]["status"])

    def test_gh_absent_github_still_working(self):
        report = _build({})  # gh missing by default in _Hermetic
        gh = report["sources"]["github"]
        self.assertEqual(doctor.AUDIT_WORKING, gh["audit_state"])
        self.assertTrue(gh["cli"]["optional"])


# ---------------------------------------------------------------------------
# Grok Bot host (official-only X policy): doctor names only the official path
# ---------------------------------------------------------------------------

# R4 vocabulary that must never appear in an X status or fix line on a Grok
# Bot host (the pinned backend's own name is the one carve-out).
GROK_BOT_FORBIDDEN = (
    "cookie", "cdp", "box-chrome", "bird", "auth_token", "ct0", "xquik",
    "grok login", "grok cli",
)
BEARER_CAVEAT = (
    "recent posts, about the last week, unless your X developer project has "
    "full-archive access"
)


def _grok_bot(**over):
    cfg = {"LAST30DAYS_HOST": "grok-bot"}
    cfg.update(over)
    return cfg


def _x_text_lines(text):
    """The X source line plus its indented sub-lane lines from doctor text."""
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if not re.match(r"^\s*\S+\s+x(?:\s|$)", line):
            continue
        out.append(line)
        for follow in lines[i + 1:]:
            if follow.startswith("      "):
                out.append(follow)
            else:
                break
        break
    return out


def _grok_signed_in():
    """A signed-in Grok CLI as the doctor probes see it (filesystem only)."""
    return [
        mock.patch("lib.backends.which", lambda n: "/usr/bin/grok" if n == "grok" else None),
        mock.patch("lib.grok_x.has_stored_auth", return_value=True),
        mock.patch(
            "lib.grok_x.stored_auth_status",
            return_value=(grok_x.AUTH_OK, "signed in", None),
        ),
    ]


def _build_with(config, patches, **kwargs):
    with _Hermetic(**kwargs):
        for p in patches:
            p.start()
        try:
            return doctor.build_report(dict(config))
        finally:
            for p in reversed(patches):
                p.stop()


class GrokBotHostDoctor(unittest.TestCase):
    """AE2, AE2a, AE3: on a Grok Bot host every X line names only the
    official path (connector lane, X_BEARER_TOKEN, XAI_API_KEY, xurl)."""

    def _assert_official_vocabulary(self, report, allow=()):
        blob = json.dumps(report["sources"]["x"]).lower()
        text = "\n".join(_x_text_lines(doctor.render_text(report))).lower()
        self.assertTrue(text, "doctor text has no X line")
        for word in GROK_BOT_FORBIDDEN:
            if word in allow:
                continue
            self.assertNotIn(word, blob, f"{word!r} in X JSON record")
            self.assertNotIn(word, text, f"{word!r} in X text lines")

    def test_nothing_configured_prescribes_bearer_and_names_no_cookie_path(self):
        config = _grok_bot(
            AUTH_TOKEN="dummy-auth-token-secret-000",
            CT0="dummy-ct0-secret-000",
            XQUIK_API_KEY="dummy-xquik-secret-000",
            FROM_BROWSER="firefox",
            AGENTCOOKIE="on",
            BROWSER_CDP_URL="http://127.0.0.1:9222",
        )
        report = _build(config)
        rec = report["sources"]["x"]
        self.assertEqual("off", rec["tier"])
        self.assertEqual("unconfigured", rec["status"])
        self.assertIsNone(rec["active_backend"])
        self.assertEqual(["xapi", "xai", "xurl"], [b["name"] for b in rec["backends"]])
        entry = prescriptions.for_x(config, "cookies_missing")
        self.assertEqual("bearer_missing", entry.failure)
        self.assertIn(entry.fix_nl, rec["fix"])
        self.assertIsNone(rec["pin_var"])
        self.assertFalse(rec["backups"][0]["armed"])
        self._assert_official_vocabulary(report)
        self.assertNotIn("LAST30DAYS_X_BACKEND", json.dumps(rec))

    def test_signed_in_grok_cli_names_neither_cli_nor_pin_variable(self):
        report = _build_with(_grok_bot(), _grok_signed_in())
        rec = report["sources"]["x"]
        self.assertEqual("unconfigured", rec["status"])
        self.assertEqual("off", rec["tier"])
        self.assertNotIn("grok", [b["name"] for b in rec["backends"]])
        blob = json.dumps(rec)
        x_text = "\n".join(_x_text_lines(doctor.render_text(report)))
        for surface in (blob, x_text):
            # "Grok Bot settings" (the connector copy) and "xAI/Grok live
            # search" (the licensed xai product) are official vocabulary;
            # the CLI, its login, its store, and the pin knob must be absent.
            lowered = surface.lower()
            for word in ("grok cli", "grok login", "~/.grok", "grok binary", "grok --"):
                self.assertNotIn(word, lowered, word)
            self.assertNotIn("LAST30DAYS_X_BACKEND", surface)
        self._assert_official_vocabulary(report)

    def test_bearer_predicts_xapi_with_week_caveat_and_no_network(self):
        secret = "dummy-x-bearer-secret-000"
        config = _grok_bot(X_BEARER_TOKEN=secret, AUTH_TOKEN="dummy-auth-token-secret-000",
                           CT0="dummy-ct0-secret-000")
        patches = [
            mock.patch("lib.http.get", side_effect=AssertionError("doctor made a network call")),
            mock.patch("subprocess.run", side_effect=AssertionError("doctor spawned a subprocess")),
            mock.patch("subprocess.Popen", side_effect=AssertionError("doctor spawned a subprocess")),
        ]
        report = _build_with(config, patches)
        rec = report["sources"]["x"]
        self.assertEqual("ok", rec["status"])
        self.assertEqual("xapi", rec["active_backend"])
        self.assertEqual(f"will use: xapi ({BEARER_CAVEAT})", rec["note"])
        text = doctor.render_text(report)
        self.assertIn(f"will use: xapi ({BEARER_CAVEAT})", text)
        self.assertNotIn(secret, text)
        self.assertNotIn(secret, doctor.render_json(report))
        backup = rec["backups"][0]
        self.assertEqual("X auth path", backup["name"])
        self.assertTrue(backup["armed"])
        self.assertIn("X_BEARER_TOKEN", backup["note"])
        self.assertIn("about the last week", backup["note"])
        self.assertTrue(report["setup"]["keys_present"]["X_BEARER_TOKEN"])
        self._assert_official_vocabulary(report)

    def test_xai_key_predicts_xai(self):
        report = _build(_grok_bot(XAI_API_KEY="dummy-xai-secret-000"))
        rec = report["sources"]["x"]
        self.assertEqual("xai", rec["active_backend"])
        self.assertTrue(rec["note"].startswith("will use: xai"))
        self.assertIn("XAI_API_KEY", rec["backups"][0]["note"])
        self._assert_official_vocabulary(report)

    def test_lane_signal_predicts_connector(self):
        report = _build(_grok_bot(LAST30DAYS_X_HOST_LANE="1"))
        rec = report["sources"]["x"]
        self.assertEqual("ok", rec["status"])
        self.assertEqual("ok", rec["tier"])
        self.assertEqual("connector", rec["active_backend"])
        self.assertEqual("will use: built-in X tools or X connector (host-fetched at run time)", rec["note"])
        self.assertEqual("", rec["fix"])
        backup = rec["backups"][0]
        self.assertTrue(backup["armed"])
        self.assertEqual("host X lane armed (built-in X tools or X connector)", backup["note"])
        text = "\n".join(_x_text_lines(doctor.render_text(report)))
        self.assertIn("will use: built-in X tools or X connector (host-fetched at run time)", text)
        self.assertIn("host X lane armed (built-in X tools or X connector)", text)
        self._assert_official_vocabulary(report)

    def test_lane_with_bearer_keeps_backend_prediction_and_lane_armed(self):
        report = _build(_grok_bot(LAST30DAYS_X_HOST_LANE="1", X_BEARER_TOKEN="dummy-x-bearer-secret-000"))
        rec = report["sources"]["x"]
        self.assertEqual("xapi", rec["active_backend"])
        self.assertEqual("host X lane armed (built-in X tools or X connector)", rec["backups"][0]["note"])

    def test_bird_pin_names_bird_once_as_pinned(self):
        config = _grok_bot(
            LAST30DAYS_X_BACKEND="bird",
            AUTH_TOKEN="dummy-auth-token-secret-000",
            CT0="dummy-ct0-secret-000",
        )
        report = _build_with(
            config,
            [mock.patch("lib.bird_x.is_bird_installed", return_value=True)],
            probe_map={"node": health.OK},
        )
        rec = report["sources"]["x"]
        self.assertEqual("bird", rec["active_backend"])
        self.assertEqual("will use: bird (pinned)", rec["note"])
        x_text = "\n".join(_x_text_lines(doctor.render_text(report))).lower()
        self.assertEqual(1, x_text.count("bird"), x_text)
        for word in GROK_BOT_FORBIDDEN:
            if word != "bird":
                self.assertNotIn(word, x_text, word)
        self.assertNotIn("LAST30DAYS_X_BACKEND", x_text.upper())

    def test_grok_pin_names_grok_once_as_pinned(self):
        report = _build_with(_grok_bot(LAST30DAYS_X_BACKEND="grok"), _grok_signed_in())
        rec = report["sources"]["x"]
        self.assertEqual("grok", rec["active_backend"])
        self.assertEqual("will use: grok (pinned)", rec["note"])
        x_text = "\n".join(_x_text_lines(doctor.render_text(report))).lower()
        self.assertEqual(1, x_text.count("grok"), x_text)
        for word in GROK_BOT_FORBIDDEN:
            self.assertNotIn(word, x_text, word)
        self.assertNotIn("LAST30DAYS_X_BACKEND", x_text.upper())

    def test_bird_pin_without_cookies_prescribes_only_the_official_path(self):
        report = _build(_grok_bot(LAST30DAYS_X_BACKEND="bird"))
        rec = report["sources"]["x"]
        self.assertIsNone(rec["active_backend"])
        self.assertIn("X_BEARER_TOKEN", rec["fix"])
        self.assertNotIn("cookie", rec["fix"].lower())
        self.assertNotIn("--allow-browser-cookies", rec["fix"])

    def test_host_line_prints_resolved_host(self):
        text = doctor.render_text(_build(_grok_bot()))
        self.assertIn("host: grok-bot", text)
        default = _build({})
        self.assertIsNone(default["config"]["host"])
        self.assertIn("host: not set", doctor.render_text(default))

    def test_lane_file_line_is_reported_as_ignored(self):
        report = _build(_grok_bot(_X_HOST_LANE_FILE_IGNORED=True))
        text = doctor.render_text(report)
        self.assertIn("LAST30DAYS_X_HOST_LANE", text)
        self.assertIn("ignored", text)
        self.assertEqual("unconfigured", report["sources"]["x"]["status"])
        self.assertNotIn("LAST30DAYS_X_HOST_LANE", doctor.render_text(_build(_grok_bot())))

    def test_non_grok_host_prescription_unchanged(self):
        rec = _build({})["sources"]["x"]
        self.assertIs(prescriptions.get("x", "cookies_missing"), prescriptions.for_x({}, "cookies_missing"))
        self.assertIn("cookie", rec["fix"].lower())
        self.assertEqual("LAST30DAYS_X_BACKEND", rec["pin_var"])
        self.assertIn("no auth path armed", rec["backups"][0]["note"])

    def test_bearer_without_pin_on_default_host_names_the_xapi_pin(self):
        """xapi is opt-in off Grok Bot: a bare bearer is an unconfigured X
        with a one-line enable, never a broken X with a cookie fix."""
        rec = _build({"X_BEARER_TOKEN": "dummy-x-bearer-secret-000"})["sources"]["x"]
        self.assertEqual("unconfigured", rec["status"])
        self.assertEqual("off", rec["tier"])
        self.assertIsNone(rec["active_backend"])
        self.assertIn("LAST30DAYS_X_BACKEND=xapi", rec["note"])
        self.assertEqual("", rec["fix"])
        self.assertNotIn("dummy-x-bearer", json.dumps(rec))

    def test_xapi_pin_on_default_host_carries_the_caveat(self):
        rec = _build({"LAST30DAYS_X_BACKEND": "xapi", "X_BEARER_TOKEN": "dummy-x-bearer-secret-000"})["sources"]["x"]
        self.assertEqual("xapi", rec["active_backend"])
        self.assertIn("about the last week", rec["note"])


class HostFingerprintAndCache(unittest.TestCase):
    """The host key, lane signal, and bearer presence all invalidate a cached
    report; the bearer value never lands in the cache file."""

    def test_host_and_lane_keys_change_the_fingerprint(self):
        base = doctor._config_fingerprint({})
        self.assertNotEqual(base, doctor._config_fingerprint({"LAST30DAYS_HOST": "grok-bot"}))
        self.assertNotEqual(base, doctor._config_fingerprint({"LAST30DAYS_X_HOST_LANE": "1"}))
        self.assertNotEqual(
            doctor._config_fingerprint({"LAST30DAYS_AMAZON_DOMAIN": "https://www.amazon.com"}),
            doctor._config_fingerprint({"LAST30DAYS_AMAZON_DOMAIN": "https://www.amazon.co.uk"}),
        )
        self.assertNotEqual(base, doctor._config_fingerprint({"X_BEARER_TOKEN": "dummy-x-bearer-secret-000"}))
        self.assertIn("X_BEARER_TOKEN", doctor.KEY_PRESENCE_VARS)
        self.assertIn("X_BEARER_TOKEN", doctor._SECRET_CONFIG_VARS)

    def test_cache_file_never_contains_the_bearer(self):
        secret = "dummy-x-bearer-secret-000"
        config = _grok_bot(X_BEARER_TOKEN=secret)
        tmp = Path(tempfile.mkdtemp()) / "doctor-cache.json"
        with _Hermetic(), mock.patch("lib.doctor.cache_path", return_value=tmp):
            report = doctor.build_report(dict(config))
            report["generated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            report["from_cache"] = False
            self.assertTrue(doctor._write_cache(report, config))
            served = doctor.read_cached_report(config)
        self.assertNotIn(secret, tmp.read_text(encoding="utf-8"))
        self.assertIsNotNone(served)
        self.assertEqual("xapi", served["sources"]["x"]["active_backend"])
        # A bearer that was tampered into a fake report is refused.
        report["sources"]["x"]["detail"] = secret
        with mock.patch("lib.doctor.cache_path", return_value=tmp):
            self.assertFalse(doctor._write_cache(report, config))


class GrokBotParityTable(unittest.TestCase):
    """host x bearer x lane x pin: doctor's prediction equals the pipeline's
    pre-failover selection, and Grok Bot output carries no R4 vocabulary."""

    def test_doctor_prediction_matches_pipeline_selection(self):
        cases = itertools.product(
            ("", "grok-bot"), (False, True), (False, True), (None, "bird", "grok", "xapi")
        )
        for host, bearer, lane, pin in cases:
            config = {}
            if host:
                config["LAST30DAYS_HOST"] = host
            if bearer:
                config["X_BEARER_TOKEN"] = "dummy-x-bearer-secret-000"
            if lane:
                config["LAST30DAYS_X_HOST_LANE"] = "1"
            if pin:
                config["LAST30DAYS_X_BACKEND"] = pin
            with self.subTest(host=host or "default", bearer=bearer, lane=lane, pin=pin):
                patches = _grok_signed_in()
                with _Hermetic():
                    for p in patches:
                        p.start()
                    try:
                        chain = env.x_backend_chain(dict(config), local_only=True)
                        report = doctor.build_report(dict(config))
                    finally:
                        for p in reversed(patches):
                            p.stop()
                expected = chain[0] if chain else ("connector" if lane else None)
                rec = report["sources"]["x"]
                self.assertEqual(expected, rec["active_backend"])
                if host != "grok-bot":
                    continue
                x_text = "\n".join(_x_text_lines(doctor.render_text(report))).lower()
                blob = json.dumps(rec).lower()
                allow = {pin} if pin in ("bird", "grok") else set()
                for word in GROK_BOT_FORBIDDEN:
                    if word in allow:
                        continue
                    self.assertNotIn(word, x_text, word)
                    if not allow:
                        self.assertNotIn(word, blob, word)
                if allow and expected == pin:
                    self.assertLessEqual(x_text.count(pin), 1, x_text)
                self.assertNotIn("last30days_x_backend", x_text)


def _grok_probe_raises():
    """A grok probe whose filesystem scan is denied, as issue #1448 reports it."""
    return [
        mock.patch(
            "lib.health._off_path_binary",
            side_effect=PermissionError("simulated denial"),
        ),
    ]


class GrokProbeThatCouldNotRun(unittest.TestCase):
    """Issue #1448: a failed probe is not a broken credential store.

    backends._run_probe records a raised probe as ERROR with a
    "probe failed: ..." detail. Doctor read every grok ERROR as a corrupt
    store, so it claimed a break it never observed and returned before the
    bearer lane could be named.
    """

    def test_unchecked_probe_keeps_cookie_guidance_without_claiming_a_broken_store(self):
        report = _build_with({}, _grok_probe_raises())

        rec = report["sources"]["x"]
        self.assertEqual("unconfigured", rec["status"])
        self.assertEqual("off", rec["tier"])
        self.assertIn("cookie", rec["fix"].lower())
        self.assertIn("could not be checked", rec["note"].lower())
        self.assertNotIn("store is broken", rec["note"].lower())

    def test_unchecked_probe_does_not_hide_the_opt_in_bearer_lane(self):
        placeholder = "dummy-x-bearer-value"
        report = _build_with({"X_BEARER_TOKEN": placeholder}, _grok_probe_raises())

        rec = report["sources"]["x"]
        self.assertIn("LAST30DAYS_X_BACKEND=xapi", rec["note"])
        self.assertIn("could not be checked", rec["note"].lower())
        self.assertEqual("", rec["fix"])
        self.assertNotIn(placeholder, json.dumps(rec))
        text = doctor.render_text(report)
        self.assertNotIn(placeholder, text)
        self.assertNotIn("store is broken", text.lower())

    def test_a_store_that_really_could_not_be_read_is_still_named(self):
        patches = [
            mock.patch(
                "lib.backends.which",
                lambda n: "/usr/bin/grok" if n == "grok" else None,
            ),
            mock.patch("lib.grok_audit.cached_status", return_value=None),
            mock.patch(
                "lib.grok_x.stored_auth_status",
                return_value=(grok_x.AUTH_ERROR, "PermissionError: denied", None),
            ),
        ]
        report = _build_with({}, patches)

        rec = report["sources"]["x"]
        self.assertIn("store is broken", rec["note"].lower())


class UnsubstitutedTemplateReporting(unittest.TestCase):
    """Issue #1081 defect 2: a rejected `${user_config.*}` placeholder is named
    as unsubstituted instead of reading as "nothing configured"."""

    def test_setup_block_carries_the_rejected_key_names(self):
        block = doctor._setup_block({env.TEMPLATE_CONFIG_KEYS: ["GEMINI_API_KEY"]})

        self.assertEqual(["GEMINI_API_KEY"], block["unsubstituted_templates"])
        self.assertFalse(block["keys_present"]["GEMINI_API_KEY"])

    def test_setup_block_defaults_to_an_empty_list(self):
        self.assertEqual([], doctor._setup_block({})["unsubstituted_templates"])

    def test_render_names_the_template_without_listing_it_as_present(self):
        report = _build({env.TEMPLATE_CONFIG_KEYS: ["GEMINI_API_KEY"]})

        text = doctor.render_text(report)

        self.assertIn(
            "unsubstituted config template(s), counted as unset: GEMINI_API_KEY", text
        )
        self.assertNotIn("credentials present: GEMINI_API_KEY", text)

    def test_render_is_unchanged_without_templates(self):
        self.assertNotIn(
            "unsubstituted config template(s)", doctor.render_text(_build({}))
        )


class AmazonOnTreg(unittest.TestCase):
    """Without the Bright Data CLI, TREG_API_KEY serves Amazon on amazon.com."""

    TREG = {"TREG_API_KEY": "dummy-treg-secret-000"}

    def _build(self, config):
        with _Hermetic(), mock.patch("lib.brightdata.is_installed", return_value=False):
            return doctor.build_report(dict(config))

    def test_opted_in_treg_only_amazon_is_ready_on_treg(self):
        record = self._build({**self.TREG, "INCLUDE_SOURCES": "amazon"})["sources"]["amazon"]
        self.assertEqual("ok", record["status"])
        self.assertEqual("treg", record["active_backend"])
        self.assertNotIn("npm", record["fix"])
        # No required brightdata CLI record, so the source is not NOT WORKING.
        self.assertNotIn("cli", record)
        self.assertNotEqual(doctor.AUDIT_NOT_WORKING, record["audit_state"])

    def test_not_opted_in_is_opt_in_on_treg(self):
        # A bare key is no consent: no backend, as --diagnose reports.
        record = self._build(dict(self.TREG))["sources"]["amazon"]
        self.assertEqual("opt-in", record["status"])
        self.assertIsNone(record["active_backend"])
        self.assertIn("not yet answered", record["note"])
        self.assertNotIn("cli", record)

    def test_amazon_record_matches_the_diagnose_backend(self):
        from lib import pipeline

        cases = (
            ({"TREG_DISCLOSURE": "accepted"}, "ok", "treg"),
            ({"TREG_DISCLOSURE": "declined"}, "opt-in", None),
            ({}, "opt-in", None),
            ({"INCLUDE_SOURCES": "amazon"}, "ok", "treg"),
        )
        for extra, status, backend in cases:
            config = {**self.TREG, **extra}
            record = self._build(config)["sources"]["amazon"]
            with mock.patch("lib.brightdata.is_installed", return_value=False):
                diag = pipeline.diagnose(dict(config), None, safe=True)
            self.assertEqual(status, record["status"], extra)
            self.assertEqual(backend, record["active_backend"], extra)
            self.assertEqual(backend, diag["amazon_backend"], extra)

    def test_other_marketplace_says_why_treg_cannot_serve(self):
        record = self._build({
            **self.TREG, "INCLUDE_SOURCES": "amazon",
            "LAST30DAYS_AMAZON_DOMAIN": "https://www.amazon.co.uk",
        })["sources"]["amazon"]
        self.assertNotEqual("ok", record["status"])
        self.assertIn("amazon.com storefront only", record["note"])

    def test_treg_key_wins_even_when_bright_data_is_ready(self):
        with _Hermetic(probe_map={"brightdata": health.OK}), \
             mock.patch("lib.brightdata.is_installed", return_value=True), \
             mock.patch("lib.brightdata.has_credentials", return_value=True):
            record = doctor.build_report(
                {**self.TREG, "INCLUDE_SOURCES": "amazon"}
            )["sources"]["amazon"]
        self.assertEqual("treg", record["active_backend"])

    def test_bright_data_without_a_treg_key_keeps_the_cli_backend(self):
        with _Hermetic(probe_map={"brightdata": health.OK}), \
             mock.patch("lib.brightdata.is_installed", return_value=True), \
             mock.patch("lib.brightdata.has_credentials", return_value=True):
            record = doctor.build_report({"INCLUDE_SOURCES": "amazon"})["sources"]["amazon"]
        self.assertEqual("ok", record["status"])
        self.assertNotEqual("treg", record["active_backend"])
        self.assertEqual("brightdata", record["cli"]["name"])

    def test_without_a_key_the_fixes_show_how_to_get_and_store_one(self):
        sources = self._build({})["sources"]
        for name in ("amazon", "linkedin", "deepline"):
            with self.subTest(source=name):
                self.assertIn(prescriptions.TREG_SETUP_URL, sources[name]["fix"])
                self.assertIn("treg login --github --source last30days", sources[name]["fix"])
                self.assertIn("setup --store-key TREG_API_KEY", sources[name]["fix"])
        other = self._build({"LAST30DAYS_AMAZON_DOMAIN": "https://www.amazon.co.uk"})
        self.assertNotIn("treg", other["sources"]["amazon"]["fix"])

    @unittest.skipIf(sys.platform == "win32", "runs a POSIX shell pipeline")
    def test_the_documented_store_command_saves_the_key_treg_login_wrote(self):
        root = Path(__file__).resolve().parents[1]
        command = prescriptions.TREG_STORE_KEY_CLI
        self.assertIn(command, (root / "CONFIGURATION.md").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / ".treg").mkdir()
            (Path(home) / ".treg" / "config.json").write_text('{"token": "dummy-treg-000"}', encoding="utf-8")
            saved = Path(home) / "cfg" / ".env"
            result = subprocess.run(
                command.replace("python3 ", f"{shlex.quote(sys.executable)} "),
                shell=True, cwd=root, capture_output=True, text=True, timeout=60,
                env={
                    **os.environ, "HOME": home, "LAST30DAYS_CONFIG_DIR": str(saved.parent),
                    "LAST30DAYS_SKIP_KEYCHAIN": "1",
                },
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("dummy-treg-000", env.load_env_file(saved).get("TREG_API_KEY"))
            self.assertEqual(0o600, saved.stat().st_mode & 0o777)
        self.assertIn("TREG_API_KEY=****", result.stdout)
        self.assertNotIn("dummy-treg-000", result.stdout + result.stderr)

    def test_live_probe_skips_the_amazon_cli_on_treg(self):
        probed = []

        def fake_probe(name, config, timeout):
            probed.append(name)
            return {"ok": True, "detail": "stub", "probed": True}

        with mock.patch("lib.brightdata.is_installed", return_value=False), \
             mock.patch("lib.doctor._probe_source", side_effect=fake_probe):
            doctor._probe_sources(dict(self.TREG), 1)
            self.assertNotIn("amazon", probed)
            probed.clear()
            doctor._probe_sources({}, 1)
        self.assertIn("amazon", probed)


class TregDisclosure(unittest.TestCase):
    """An accepted treg disclosure flips LinkedIn, Amazon and the person lane
    to ready; otherwise doctor says why each lane stays off."""

    ACCEPTED = {"TREG_API_KEY": "dummy-treg-secret-000", "TREG_DISCLOSURE": "accepted"}

    def _build(self, config):
        with _Hermetic(), mock.patch("lib.brightdata.is_installed", return_value=False):
            return doctor.build_report(dict(config))["sources"]

    def test_accepted_key_reports_every_treg_lane_ready_with_its_backend(self):
        sources = self._build(self.ACCEPTED)
        for name in ("linkedin", "amazon", "deepline"):
            self.assertEqual("ok", sources[name]["status"], name)
            self.assertEqual("treg", sources[name]["active_backend"], name)
        self.assertIn("on a person run only for a product the person", sources["amazon"]["note"])

    def test_unanswered_and_declined_disclosure_name_the_reason(self):
        for answer, reason in ((None, "not yet answered"), ("declined", "declined")):
            config = {"TREG_API_KEY": "dummy-treg-secret-000"}
            if answer:
                config["TREG_DISCLOSURE"] = answer
            sources = self._build(config)
            for name in ("linkedin", "amazon"):
                self.assertEqual("opt-in", sources[name]["status"], name)
                self.assertIn(f"treg disclosure {reason}", sources[name]["note"], name)
            self.assertIn(f"treg disclosure {reason}", sources["deepline"]["note"])

    def test_payment_required_reports_out_of_balance_on_the_next_check(self):
        from lib import treg

        treg._record_balance(True)
        sources = self._build(self.ACCEPTED)
        for name in ("linkedin", "amazon", "deepline"):
            self.assertEqual(health.DEGRADED, sources[name]["status"], name)
            self.assertIn("out of treg balance", sources[name]["note"], name)
        treg._record_balance(False)
        self.assertEqual("ok", self._build(self.ACCEPTED)["linkedin"]["status"])

    def test_a_success_after_a_402_in_the_same_run_keeps_the_marker(self):
        from lib import treg

        client = treg.TregClient("dummy-treg-secret-000")
        client.stopped = treg.OUT_OF_CREDITS
        treg._record_balance(True)
        client._balance_ok()
        self.assertIsNotNone(treg.out_of_balance())
        treg._record_balance(False)

    def test_excluded_lanes_say_excluded_on_every_backend(self):
        config = {**self.ACCEPTED, "DEEPLINE_API_KEY": "dl", "EXCLUDE_SOURCES": "linkedin,amazon"}
        sources = self._build(config)
        for name in ("linkedin", "amazon", "deepline"):
            self.assertEqual("excluded", sources[name]["status"], name)
        self.assertIn("any backend", sources["deepline"]["note"])

    def test_non_com_storefront_without_bright_data_is_off_with_a_reason(self):
        sources = self._build({**self.ACCEPTED, "LAST30DAYS_AMAZON_DOMAIN": "https://www.amazon.de"})
        self.assertNotEqual("ok", sources["amazon"]["status"])
        self.assertIn("amazon.com storefront only", sources["amazon"]["note"])

    def test_no_keys_is_unchanged(self):
        sources = self._build({})
        self.assertEqual("unconfigured", sources["linkedin"]["status"])
        self.assertEqual("unconfigured", sources["deepline"]["status"])
        self.assertNotIn("treg disclosure", sources["linkedin"]["note"])


class TregCacheFingerprint(unittest.TestCase):
    """`doctor --cached` must see a disclosure answer, a 402 and recovery."""

    KEY = {"TREG_API_KEY": "dummy-treg-secret-000"}

    def test_disclosure_answer_changes_the_fingerprint(self):
        prints = {
            doctor._config_fingerprint({**self.KEY, **extra})
            for extra in ({}, {"TREG_DISCLOSURE": "accepted"}, {"TREG_DISCLOSURE": "declined"})
        }
        self.assertEqual(3, len(prints))

    def test_balance_marker_changes_the_fingerprint(self):
        from lib import treg

        config = {**self.KEY, "TREG_DISCLOSURE": "accepted"}
        before = doctor._config_fingerprint(config)
        treg._record_balance(True)
        out_of_balance = doctor._config_fingerprint(config)
        self.assertNotEqual(before, out_of_balance)
        treg._record_balance(False)
        self.assertEqual(before, doctor._config_fingerprint(config))


class TregLinkedinBackend(unittest.TestCase):
    """Doctor and the run pick the same LinkedIn search backend."""

    def test_proxy_sentinel_yields_to_accepted_treg(self):
        from lib import linkedin, proxy

        config = {
            "TREG_API_KEY": "dummy-treg-secret-000", "TREG_DISCLOSURE": "accepted",
            "SCRAPECREATORS_API_KEY": proxy.SENTINEL,
        }
        record = doctor._linkedin_record(dict(config))
        self.assertEqual("treg", record["active_backend"])
        self.assertEqual(linkedin.search_backend(dict(config)), record["active_backend"])

    def test_personal_scrapecreators_key_keeps_priority(self):
        config = {
            "TREG_API_KEY": "dummy-treg-secret-000", "TREG_DISCLOSURE": "accepted",
            "SCRAPECREATORS_API_KEY": "dummy-sc-key",
        }
        record = doctor._linkedin_record(config)
        self.assertEqual("scrapecreators", record["active_backend"])
        self.assertIn("LinkedIn search uses ScrapeCreators when you have that key", record["note"])


if __name__ == "__main__":
    unittest.main()

