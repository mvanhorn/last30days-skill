"""Persistent web backend selection keeps all research on the requested lane."""

import pytest

from lib import backends, competitors, env, grounding, resolve


WINDOW = ("2026-11-01", "2026-12-01")


@pytest.mark.parametrize("internal", [False, True])
@pytest.mark.parametrize("requested, excluded, expected", [
    (["hackernews"], "", {"hackernews"}),
    (["hackernews", "web"], "", {"hackernews", "grounding"}),
    (["hackernews", "web"], "web", {"hackernews"}),
])
def test_pinned_backend_respects_source_selection(monkeypatch, internal, requested, excluded, expected):
    from lib import pipeline

    calls = []

    def retrieve(**kwargs):
        calls.append(kwargs["source"])
        return [], {}

    monkeypatch.setattr(pipeline, "_retrieve_stream", retrieve)
    pipeline.run(
        topic="air fryer", depth="quick", mock=True, requested_sources=requested,
        config={"LAST30DAYS_WEB_BACKEND": "brave", "EXCLUDE_SOURCES": excluded},
        internal_subrun=internal, web_backend=None if internal else "brave",
    )
    assert set(calls) == expected


def test_config_loads_the_web_backend_pin(monkeypatch):
    monkeypatch.setenv("LAST30DAYS_WEB_BACKEND", "parallel-mcp")
    assert env.get_config()["LAST30DAYS_WEB_BACKEND"] == "parallel-mcp"


def test_config_precedence_for_persistent_web_backend(monkeypatch):
    monkeypatch.setattr(env, "_load_config_files", lambda *args, **kwargs: (
        {"LAST30DAYS_WEB_BACKEND": "brave"},
        {"LAST30DAYS_WEB_BACKEND": "keyless"}, None,
    ))
    monkeypatch.delenv("LAST30DAYS_WEB_BACKEND", raising=False)
    assert env.get_config()["LAST30DAYS_WEB_BACKEND"] == "keyless"
    monkeypatch.setenv("LAST30DAYS_WEB_BACKEND", "parallel-mcp")
    assert env.get_config()["LAST30DAYS_WEB_BACKEND"] == "parallel-mcp"


def test_web_dispatch_does_not_fallback_when_pinned_backend_fails(monkeypatch):
    calls = []
    def fail_selected(backend, *args, **kwargs):
        calls.append(backend)
        raise RuntimeError("failed")
    monkeypatch.setattr(grounding, "_web_search_with", fail_selected)
    with pytest.raises(RuntimeError, match="failed"):
        grounding.web_search("topic", WINDOW, {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "BRAVE_API_KEY": "key"})
    assert calls == ["parallel-mcp"]


def test_web_dispatch_uses_persistent_pin_instead_of_available_paid_key(monkeypatch):
    seen = []
    monkeypatch.setattr(grounding, "_web_search_with", lambda backend, *args, **kwargs: (seen.append(backend) or [], {}))
    config = {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "BRAVE_API_KEY": "dummy"}
    grounding.web_search("topic", WINDOW, config)
    assert seen == ["parallel-mcp"]


def test_explicit_auto_overrides_persistent_pin(monkeypatch):
    seen = []
    monkeypatch.setattr(grounding, "_web_search_with", lambda backend, *args, **kwargs: (seen.append(backend) or [], {}))
    config = {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "BRAVE_API_KEY": "dummy"}
    grounding.web_search("topic", WINDOW, config, backend="auto")
    assert seen == ["brave"]


def test_bad_config_pin_fails_closed(monkeypatch):
    seen = []
    monkeypatch.setattr(grounding, "_web_search_with", lambda backend, *args, **kwargs: (seen.append(backend) or [], {}))
    with pytest.raises(ValueError, match="LAST30DAYS_WEB_BACKEND"):
        grounding.web_search("topic", WINDOW, {"LAST30DAYS_WEB_BACKEND": "typo", "BRAVE_API_KEY": "dummy"})
    assert seen == []


def test_resolve_and_competitor_discovery_accept_explicit_keyless_pin(monkeypatch):
    config = {"LAST30DAYS_WEB_BACKEND": "parallel-mcp"}
    assert resolve._has_backend(config)
    assert competitors._has_backend(config)
    result = backends.resolve("web", config)
    assert result.pinned and result.pin == "parallel-mcp"


def test_competitor_discovery_does_not_call_exa_when_another_backend_is_pinned(monkeypatch):
    config = {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "EXA_API_KEY": "dummy"}
    monkeypatch.setattr(competitors, "_exa_competitor_items", lambda *args: pytest.fail("unexpected paid Exa call"))
    monkeypatch.setattr(grounding, "web_search", lambda *args, **kwargs: ([], {}))
    assert competitors.discover_competitors("Acme", 2, config, is_company=True) == []


def test_explicit_auto_overrides_persistent_pin_in_doctor():
    result = backends.resolve("web", {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "BRAVE_API_KEY": "key"}, pin="auto")
    assert not result.pinned
    assert result.active_backend == "brave"


def test_none_pin_disables_search_and_is_reported_by_doctor():
    config = {"LAST30DAYS_WEB_BACKEND": "none", "BRAVE_API_KEY": "key"}
    assert not resolve._has_backend(config)
    result = backends.resolve("web", config)
    assert result.pinned and result.pin == "none" and result.active_backend is None
    assert "disabled" in result.summary


def test_shortform_pin_does_not_fall_back_to_other_paid_providers(monkeypatch):
    from lib import parallel_mcp, shortform_oss

    config = {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "SERPER_API_KEY": "key"}
    calls = []
    def fail_selected(*args, **kwargs):
        calls.append((args, kwargs))
        raise RuntimeError("unavailable")
    monkeypatch.setattr(parallel_mcp, "search", fail_selected)
    monkeypatch.setattr(shortform_oss, "_serper_links", lambda *args, **kwargs: pytest.fail("unexpected paid fallback"))
    assert shortform_oss.discover_urls("tiktok", "example", config, 3) == ([], "none")
    assert len(calls) == 1
    assert calls[0][1]["count"] == 3


def test_company_discovery_does_not_call_exa_under_another_pin(monkeypatch):
    from lib import company_resolve

    monkeypatch.setattr(grounding, "exa_company_search", lambda *args, **kwargs: pytest.fail("unexpected Exa call"))
    assert company_resolve._exa_site_fallback("Acme", {"LAST30DAYS_WEB_BACKEND": "keyless", "EXA_API_KEY": "key"}) == {}


def test_doctor_cache_invalidates_when_web_pin_changes():
    from lib import doctor

    assert doctor._config_fingerprint({}) != doctor._config_fingerprint({"LAST30DAYS_WEB_BACKEND": "parallel-mcp"})


def test_doctor_exposes_effective_pin_to_host():
    from lib import doctor

    pinned = doctor._chained_record("web", {"LAST30DAYS_WEB_BACKEND": "parallel-mcp"})
    assert pinned["pinned"] is True
    assert pinned["active_backend"] == "parallel-mcp"
    overridden = doctor._chained_record("web", {"LAST30DAYS_WEB_BACKEND": "parallel-mcp", "_web_backend_override": "auto"})
    assert overridden["pinned"] is False


@pytest.mark.parametrize("host_signal", ["LAST30DAYS_NATIVE_SEARCH", "CLAUDECODE"])
@pytest.mark.parametrize("pin, status", [("keyless", "degraded"), ("exa", "missing")])
def test_doctor_reports_pinned_web_backend_on_native_search_host(host_signal, pin, status):
    from lib import doctor

    record = doctor._chained_record("web", {host_signal: "1", "LAST30DAYS_WEB_BACKEND": pin})
    assert record["pinned"] is True
    assert record["status"] == status
    assert "host's own web search serves this run" not in record["note"]
    if pin == "keyless":
        assert record["active_backend"] == "keyless"
        assert "will use: keyless" in record["note"]
    else:
        assert record["active_backend"] is None
        assert record["requires"] == "EXA_API_KEY"
        assert "EXA_API_KEY" in record["fix"]


def test_explicit_keyless_pin_remains_available_on_native_search_host():
    result = backends.resolve("web", {"LAST30DAYS_NATIVE_SEARCH": "1"}, pin="keyless")
    assert result.pinned and result.active_backend == "keyless"


def test_job_search_fallback_uses_pin_and_none_disables_it(monkeypatch):
    from lib import jobs

    calls = []
    monkeypatch.setattr(grounding, "web_search", lambda *args, **kwargs: (calls.append(kwargs["backend"]) or [], {}))
    jobs.search_jobs_web("Acme", WINDOW, {"LAST30DAYS_WEB_BACKEND": "parallel-mcp"})
    jobs.search_jobs_web("Acme", WINDOW, {"LAST30DAYS_WEB_BACKEND": "none"})
    assert calls == ["parallel-mcp"]


def test_cli_passes_explicit_auto_override_to_doctor(monkeypatch):
    import sys
    import last30days as cli
    from lib import doctor

    received = []
    monkeypatch.setattr(cli.env, "get_config", lambda **kwargs: {"LAST30DAYS_WEB_BACKEND": "parallel-mcp"})
    monkeypatch.setattr(doctor, "run", lambda config, **kwargs: received.append((config, kwargs)) or 0)
    monkeypatch.setattr(sys, "argv", ["last30days.py", "doctor", "--cached", "--json", "--web-backend", "auto"])
    assert cli.main() == 0
    config, options = received[0]
    assert config["_web_backend_override"] == "auto"
    assert options["cached"] and options["emit_json"]


def test_shortform_availability_reports_missing_pinned_api_key():
    assert env.shortform_discovery_sources({"LAST30DAYS_WEB_BACKEND": "exa"}) == []
    assert env.shortform_discovery_sources({"LAST30DAYS_WEB_BACKEND": "parallel-mcp"}) == ["parallel-mcp"]


def test_cache_default_matches_auto_and_records_persistent_preference():
    import last30days as cli

    args = cli.build_parser().parse_args([])
    assert cli._cache_research_options(args)["web_backend"] == "auto"
    assert cli._cache_research_options(args, {"LAST30DAYS_WEB_BACKEND": "parallel-mcp"})["web_backend"] == "parallel-mcp"
