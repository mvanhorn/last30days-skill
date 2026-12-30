import os
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
READMES = {
    "English": ROOT / "README.md",
    "Français": ROOT / "i18n" / "README.fr.md",
    "Deutsch": ROOT / "i18n" / "README.de.md",
    "Español": ROOT / "i18n" / "README.es.md",
    "Português (Brasil)": ROOT / "i18n" / "README.pt-BR.md",
    "日本語": ROOT / "i18n" / "README.ja.md",
    "简体中文": ROOT / "i18n" / "README.zh-CN.md",
    "繁體中文": ROOT / "i18n" / "README.zh-TW.md",
    "العربية": ROOT / "i18n" / "README.ar.md",
    "فارسی": ROOT / "i18n" / "README.fa.md",
    "Türkçe": ROOT / "i18n" / "README.tr.md",
    "Tiếng Việt": ROOT / "i18n" / "README.vi.md",
    "Русский": ROOT / "i18n" / "README.ru.md",
    "Українська": ROOT / "i18n" / "README.uk.md",
    "Bahasa Indonesia": ROOT / "i18n" / "README.id.md",
    "한국어": ROOT / "i18n" / "README.ko.md",
}


def _navigation(current: str) -> str:
    current_dir = READMES[current].parent
    return " | ".join(
        label
        if label == current
        else f"[{label}]({os.path.relpath(path, current_dir).replace(chr(92), '/')})"
        for label, path in READMES.items()
    )


def _code_blocks(text: str) -> list[str]:
    return re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.DOTALL)


def _code_commands(text: str) -> list[str]:
    return [
        line
        for block in _code_blocks(text)
        for line in block.splitlines()
        if line and not line.lstrip().startswith("#")
    ]


def _relative_link_targets(text: str) -> set[str]:
    destinations = re.findall(r"\]\(([^)]+)\)", text)
    return {
        destination.split("#", 1)[0]
        for destination in destinations
        if destination
        and not destination.startswith(("#", "http://", "https://", "mailto:"))
    }


def _external_link_targets(text: str) -> set[str]:
    return {
        destination
        for destination in re.findall(r"\]\(([^)]+)\)", text)
        if destination.startswith(("http://", "https://"))
    }


def test_readme_translations_preserve_structure_and_commands() -> None:
    english = READMES["English"].read_text(encoding="utf-8")
    expected_code_commands = _code_commands(english)
    expected_code_fences = english.count("```")
    expected_external_links = _external_link_targets(english)
    expected_table_structure = [
        line.count("|") for line in english.splitlines() if line.startswith("|")
    ]
    expected_ordered_items = len(re.findall(r"^\d+\. ", english, flags=re.MULTILINE))

    for label, path in READMES.items():
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert lines[0] == "# /last30days"
        assert lines[2] == _navigation(label)
        assert text.count("```") == expected_code_fences
        assert _code_commands(text) == expected_code_commands
        assert "`py -3 -I scripts/build_skill.py`" in text, path.name
        assert _external_link_targets(text) == expected_external_links
        assert [line.count("|") for line in lines if line.startswith("|")] == (
            expected_table_structure
        )
        assert len(re.findall(r"^\d+\. ", text, flags=re.MULTILINE)) == expected_ordered_items
        assert not re.search(r"(?:ZXQ|XXQ|ZZQ|ZZZ)\d", text)
        assert not re.search(r"^＃", text, flags=re.MULTILINE)
        assert not re.search(r"\]\([^)]+\)\]", text)


def test_readme_translation_relative_links_exist() -> None:
    for path in READMES.values():
        for target in _relative_link_targets(path.read_text(encoding="utf-8")):
            assert (path.parent / target).resolve().exists(), (
                f"{path.name}: missing relative link target {target}"
            )


def test_every_readme_links_the_chatgpt_work_upload_report() -> None:
    for path in READMES.values():
        lines = path.read_text(encoding="utf-8").splitlines()
        notes = [line for line in lines if "CONFIGURATION.md#chatgpt-work" in line]
        assert len(notes) == 1, path.name
        for detail in ("ChatGPT Work", "v3.31.0", "HTTP 422", "skill did not pass the safety scan"):
            assert detail in notes[0], path.name


def test_every_readme_lists_web_search_options() -> None:
    for path in READMES.values():
        rows = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("|") and "CONFIGURATION.md#web-search-backend-priority" in line
        ]
        assert len(rows) == 1, path.name
        for option in ("Brave", "Exa", "Serper", "Parallel", "`--web-backend=parallel-mcp`"):
            assert option in rows[0], f"{path.name}: missing {option}"


def test_every_readme_lists_yahoo_finance_as_a_source() -> None:
    for path in READMES.values():
        rows = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("| **Yahoo Finance** |")
        ]
        assert len(rows) == 1, path.name
        assert "`yahoo-finance-pp-cli`" in rows[0], path.name
        assert rows[0].count("|") == 3, path.name


def test_every_readme_lists_the_chinese_developer_sources() -> None:
    for path in READMES.values():
        text = path.read_text(encoding="utf-8")
        juejin_rows = [
            line for line in text.splitlines() if line.startswith("| **Juejin** |")
        ]
        v2ex_rows = [
            line for line in text.splitlines() if line.startswith("| **V2EX** |")
        ]
        assert len(juejin_rows) == 1, f"{path.name}: expected 1 Juejin row, got {len(juejin_rows)}"
        assert len(v2ex_rows) == 1, f"{path.name}: expected 1 V2EX row, got {len(v2ex_rows)}"
        jr = juejin_rows[0]
        vr = v2ex_rows[0]
        assert "`--search juejin`" in jr and "INCLUDE_SOURCES=juejin" in jr, path.name
        assert "`--search v2ex`" in vr and "INCLUDE_SOURCES=v2ex" in vr, path.name
        assert jr.count("|") == 3, path.name
        assert vr.count("|") == 3, path.name


def test_every_readme_has_stars_badge_cta_repo_hosted_chart_and_star_check_disclosure() -> None:
    for path in READMES.values():
        text = path.read_text(encoding="utf-8")
        assert "img.shields.io/github/stars/mvanhorn/last30days-skill" in text, path.name
        assert 'href="https://github.com/mvanhorn/last30days-skill/stargazers"' in text, path.name
        assert (
            "raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-light.svg"
            in text
        ), path.name
        assert (
            "raw.githubusercontent.com/mvanhorn/last30days-skill/star-history-assets/star-history-dark.svg"
            in text
        ), path.name
        assert "star-history.dera.page" not in text, path.name
        for token in ("star-prompt.json", "LAST30DAYS_NO_STAR_PROMPT=1", "--dismiss-star-prompt", "--star-repo"):
            assert token in text, f"{path.name}: missing {token}"
