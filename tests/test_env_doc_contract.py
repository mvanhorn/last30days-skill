from __future__ import annotations

import re
from pathlib import Path
from unittest import mock

from lib import env
from tests.skill_contract import contract_documents


ROOT = Path(__file__).resolve().parents[1]
DOC_PATHS = [
    ROOT / "skills" / "last30days" / "SKILL.md",
    ROOT / "README.md",
    ROOT / "CONFIGURATION.md",
]
CONFIG_ENV_KEY_RE = re.compile(
    r"(?<![A-Z0-9_])(?:"
    r"LAST30DAYS_[A-Z0-9_]+|"
    r"(?:XAI|GOOGLE|GEMINI|GOOGLE_GENAI|XIAOHONGSHU|SCRAPECREATORS|APIFY|"
    r"BSKY|TRUTHSOCIAL|BRAVE|EXA|SERPER|OPENROUTER|PERPLEXITY|PARALLEL|"
    r"XQUIK|GROQ|DEEPLINE|TREG|DATAFORTOK)_[A-Z0-9_]+|"
    r"OPENAI_API_KEY|AUTH_TOKEN|CT0|FROM_BROWSER|INCLUDE_SOURCES|"
    r"EXCLUDE_SOURCES|SETUP_COMPLETE|FUN_LEVEL|X_BEARER_TOKEN"
    r")(?![A-Z0-9_])"
)
DOC_ONLY_KEYS = {
    "LAST30DAYS_API_BASE",
    "LAST30DAYS_API_KEY",
    "LAST30DAYS_API_MODE",
    "LAST30DAYS_CACHE_DIR",
    "LAST30DAYS_MCP_ALLOW_BROWSER_COOKIES",
    "LAST30DAYS_MCP_TIMEOUT",
    "LAST30DAYS_PYTHON",
    # Watchlist owns these private per-run subprocess variables; they are not user configuration.
    "LAST30DAYS_USAGE_JOURNAL",
    "LAST30DAYS_USAGE_NONCE",
    # Read from the process environment before or outside get_config
    # (config-dir override, Keychain/pass source switches), so they are
    # documented in CONFIGURATION.md without being config keys.
    "LAST30DAYS_CONFIG_DIR",
    "LAST30DAYS_PASS_PREFIX",
    "LAST30DAYS_SKIP_KEYCHAIN",
    # LAW 7 host-plan gate: process environment only, so a .env line can
    # neither make a cron run look agent-hosted nor silently lift the gate.
    "LAST30DAYS_ALLOW_ENGINE_PLAN",
    "LAST30DAYS_HOST_AGENT",
    # Set per run by a wrapper (the MCP `research` tool) and read from the
    # process environment only, so a .env line cannot drop the Jobs Digest
    # from every run.
    "LAST30DAYS_NO_JOBS_DIGEST",
    # Same wrapper, same reason: a .env line cannot turn the patent lane off
    # for every run.
    "LAST30DAYS_NO_PATENT_DIGEST",
    # Same wrapper, same reason: a .env line cannot drop the report checklist.
    "LAST30DAYS_NO_REPORT_CHECKLIST",
    # Same wrapper, same reason: a .env line cannot opt ambient tokens into xapi.
    "LAST30DAYS_X_API_OPT_IN",
    # A project .env must not opt the operator into sending post URLs
    # to a third-party metrics provider. Read only from the process.
    "LAST30DAYS_INSTAGRAM_METRICS",
    # Same wrapper: the MCP server passes its build version for the report
    # badge, read from the process environment only.
    "LAST30DAYS_VERSION",
    # Optional Rust accelerator controls are read from the process environment
    # only so a .env file cannot redirect the executed binary or worker policy.
    "LAST30DAYS_ENGINE",
    "LAST30DAYS_RUST_BIN",
    "LAST30DAYS_RUST_TIMEOUT",
}


def _neutral_secret_sources():
    return (
        mock.patch.object(env, "_load_keychain", return_value={}),
        mock.patch.object(env, "_load_pass", return_value={}),
    )


def _documented_env_keys() -> set[str]:
    keys: set[str] = set()
    for path in DOC_PATHS:
        keys.update(CONFIG_ENV_KEY_RE.findall(path.read_text(encoding="utf-8")))
    for text in contract_documents().values():
        keys.update(CONFIG_ENV_KEY_RE.findall(text))
    return keys


def test_registered_user_config_keys_round_trip_from_env_file(tmp_path, monkeypatch):
    config_file = tmp_path / ".env"
    config_file.write_text(
        "FUN_LEVEL=high\nLAST30DAYS_REPORT_CACHE_TTL_SECONDS=120\n",
        encoding="utf-8",
    )
    config_file.chmod(0o600)
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("FUN_LEVEL", raising=False)
    monkeypatch.delenv("LAST30DAYS_REPORT_CACHE_TTL_SECONDS", raising=False)
    monkeypatch.setattr(env, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(env, "CONFIG_FILE", config_file)
    monkeypatch.chdir(tmp_path)

    keychain, pass_store = _neutral_secret_sources()
    with keychain, pass_store:
        config = env.get_config()

    assert config["FUN_LEVEL"] == "high"
    assert config["LAST30DAYS_REPORT_CACHE_TTL_SECONDS"] == "120"


def test_documented_env_keys_are_registered_in_get_config(tmp_path, monkeypatch):
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(env, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(env, "CONFIG_FILE", tmp_path / "does-not-exist.env")
    monkeypatch.chdir(tmp_path)

    keychain, pass_store = _neutral_secret_sources()
    with keychain, pass_store:
        registered_keys = set(env.get_config())

    missing = sorted(_documented_env_keys() - DOC_ONLY_KEYS - registered_keys)

    assert missing == []
