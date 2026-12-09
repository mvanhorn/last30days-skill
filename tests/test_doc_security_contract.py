"""Security-copy contract tests for local reads and credential destinations."""

from __future__ import annotations

from pathlib import Path

from tests.skill_contract import contract_documents, reference_text

ROOT = Path(__file__).resolve().parents[1]
CONFIGURATION = ROOT / "CONFIGURATION.md"
README = ROOT / "README.md"
SKILL_MD = ROOT / "skills" / "last30days" / "SKILL.md"
UI_PY = ROOT / "skills" / "last30days" / "scripts" / "lib" / "ui.py"


def test_cookie_setup_requires_explicit_allow_flag_in_docs():
    config = CONFIGURATION.read_text(encoding="utf-8")
    skill = reference_text("setup-wizard")
    assert "setup --allow-browser-cookies" in config
    assert "setup --allow-browser-cookies" in skill
    assert "Unset = no browser-cookie reads" in config


def test_project_config_trust_is_documented():
    config = CONFIGURATION.read_text(encoding="utf-8")
    skill = reference_text("setup-wizard")
    assert "LAST30DAYS_TRUST_PROJECT_CONFIG=1" in config
    assert "LAST30DAYS_TRUST_PROJECT_CONFIG=1" in skill
    assert "Folder-mode hosts such as Codex desktop do not trust hidden project config by default" in config


def test_codex_auth_not_advertised_as_openai_fallback():
    config = CONFIGURATION.read_text(encoding="utf-8")
    assert "Codex ChatGPT auth" in config
    assert "intentionally not used" in config
    assert "or Codex auth" not in config


def test_preflight_permission_contract_is_documented():
    config = CONFIGURATION.read_text(encoding="utf-8")
    skill = SKILL_MD.read_text(encoding="utf-8")
    readme = README.read_text(encoding="utf-8")

    for text in (config, skill, readme):
        assert "--preflight" in text
    assert "without reading browser cookies, writing setup/config/report files, or running research" in config
    assert "does not read browser-cookie values" in skill
    assert "without reading cookies, writing files, or running research" in readme


def test_security_copy_avoids_stale_cookie_and_endpoint_claims():
    skill = SKILL_MD.read_text(encoding="utf-8")
    for document in contract_documents().values():
        assert "no browser session access" not in document
        assert "OpenAI key only goes to api.openai.com" not in document
        assert "pass `--agent` for non-interactive report output" not in document
    assert "Codex ChatGPT auth" in skill
    assert "Endpoint destinations follow configured provider base URLs" in skill
    assert "do not read browser-cookie values" in skill


def test_security_copy_names_official_x_api_and_host_envelope():
    """The always-loaded security contract identifies both official X lanes."""
    skill = SKILL_MD.read_text(encoding="utf-8")
    security = skill[skill.index("## Security & Permissions"):]
    assert "api.x.com" in security
    assert "X_BEARER_TOKEN" in security
    assert "--x-posts" in security
    assert "sent only in the Authorization header" in security
    assert "no X backend is called" in security


def test_security_copy_discloses_company_lookup_and_share_price_calls():
    """Both keyless company calls are named with what each one receives."""
    skill = SKILL_MD.read_text(encoding="utf-8")
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    skill_section = skill[skill.index("## Security & Permissions"):]
    network = security[security.index("### Network"):security.index("### Hosted reasoning models")]
    for text in (skill_section, network):
        assert "wikidata.org" in text
        assert "yahoo-finance-pp-cli" in text
        assert "ticker" in text
        assert "company name" in text
        assert "topic text" in text
    setup_installs = next(
        line for line in security.splitlines() if line.startswith("- First-run setup installs")
    )
    assert "Yahoo Finance" in setup_installs
    assert "`yahoo-finance-pp-cli`" in security[: security.index("## Supported versions")]


def test_configuration_documents_the_yahoo_finance_requirement():
    config = CONFIGURATION.read_text(encoding="utf-8")
    row = next(line for line in config.splitlines() if line.startswith("| Yahoo Finance |"))
    assert "`yahoo-finance-pp-cli` on PATH" in row
    assert "install yahoo-finance --cli-only" in row
    assert "listed company" in row
    assert row.count("|") == 5


def test_scrapecreators_copy_uses_canonical_free_call_count():
    text = "\n".join(
        [
            CONFIGURATION.read_text(encoding="utf-8"),
            README.read_text(encoding="utf-8"),
            *contract_documents().values(),
            UI_PY.read_text(encoding="utf-8"),
        ]
    )
    assert "10,000 free calls" in text
    assert "100 free credits" not in text
    assert "1,000 free" not in text


def test_security_policy_documents_lifecycle_hooks_and_harvest():
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    skill = SKILL_MD.read_text(encoding="utf-8")
    for token in (
        "hook_installer.py",
        "capture_brief_hook.py",
        ".claude-plugin/hooks.json",
        "setup --install-hooks",
        "setup --uninstall-hooks",
        "LAST30DAYS_AUTO_CAPTURE=off",
        "library harvest",
        "<save_dir>/finished/*.md",
    ):
        assert token in security, f"missing {token!r} in SECURITY.md"
    security_section = skill[skill.index("## Security & Permissions"):]
    assert "capture_brief_hook.py" in security_section
    assert "setup --install-hooks" in security_section
    assert "LAST30DAYS_AUTO_CAPTURE=off" in security_section


def test_skill_tree_avoids_digg_shortlinks_and_remote_shell_installer_urls():
    skill_dir = ROOT / "skills" / "last30days"
    for path in sorted(skill_dir.rglob("*")):
        if not path.is_file() or path.suffix in {".png", ".jpg", ".jpeg", ".gif", ".mp3", ".pyc"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert "di.gg/" not in text, f"shortlink di.gg/ found in {path.relative_to(ROOT)}"
        assert "x.ai/cli/install.sh" not in text, (
            f"remote installer script URL found in {path.relative_to(ROOT)}"
        )


def test_skill_md_avoids_failure_suppression_wording_and_states_setup_credential_boundary():
    skill = SKILL_MD.read_text(encoding="utf-8")
    assert "internal failures in the deliverable" not in skill
    assert "Never add debug/data-quality warnings" not in skill
    assert "never load raw key, token, or cookie values into model context" in skill


def test_chatgpt_work_compatibility_is_documented():
    """ChatGPT Work is not officially supported due to safety scanner rejecting cookie extraction."""
    readme = README.read_text(encoding="utf-8")
    config = CONFIGURATION.read_text(encoding="utf-8")
    skill = SKILL_MD.read_text(encoding="utf-8")
    
    # README should note ChatGPT Work is not supported
    assert "ChatGPT Work" in readme
    assert "Not officially supported" in readme
    assert "safety scan" in readme.lower()
    
    # All translated READMEs must mirror the substantive warning (AGENTS.md rule)
    translation_suffixes = [
        "fr", "de", "es", "pt-BR", "ja", "zh-CN",
        "ar", "fa", "tr", "vi", "ru", "uk",
    ]
    for suffix in translation_suffixes:
        text = (ROOT / f"README.{suffix}.md").read_text(encoding="utf-8")
        assert "ChatGPT Work" in text, f"README.{suffix}.md missing ChatGPT Work warning"
        assert "skill did not pass the safety scan" in text, (
            f"README.{suffix}.md missing safety-scan wording"
        )
    
    # CONFIGURATION.md should have a dedicated section
    assert "### ChatGPT Work" in config
    assert "Not officially supported" in config
    assert "safety scanner rejects" in config.lower()
    assert "browser-cookie extraction" in config.lower()
    
    # SKILL.md Security section should note the limitation with an
    # absolute repository link (CONFIGURATION.md is not in the installed skill)
    security_section = skill[skill.index("## Security & Permissions"):]
    assert "ChatGPT Work" in security_section
    assert "not officially supported" in security_section.lower()
    assert "safety scanner" in security_section.lower()
    assert (
        "https://github.com/mvanhorn/last30days-skill/blob/main/CONFIGURATION.md#chatgpt-work"
        in security_section
    )
    assert "see CONFIGURATION.md §" not in security_section
