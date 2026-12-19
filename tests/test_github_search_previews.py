"""Keyword search previews should carry the source's text past a decorative preamble."""

import pytest

from lib import github


IMAGE = "![Screenshot](https://example.org/" + "a" * 85 + ".png)"
HTML_IMAGE = '<img src="https://example.org/' + "b" * 130 + '.png" alt="Screen" />'
COMMENT = "<!-- " + "Contributor template. " * 18 + "-->"
GUIDE = "Use File > Export Subtitles to save the selected timeline clips. [Guide](https://example.org/guide)"


def preview(body):
    row = {"title": "Export subtitles", "body": body, "html_url": "https://github.com/editor/app/issues/7"}
    [item] = github.parse_github_response({"items": [row], "context": {"core": "subtitles"}})
    return item["snippet"]


@pytest.mark.parametrize("preamble", [
    (IMAGE + "\r\n") * 3,
    (HTML_IMAGE + "\n\n") * 2,
    COMMENT,
    IMAGE + "\n" + COMMENT + "\n",
])
def test_whole_preview_spent_on_markup_recovers_the_linked_workflow(preamble):
    assert preview(preamble + "\n" + GUIDE) == GUIDE


def test_source_description_after_linked_issues():
    references = "## Fixed issues / References\n\n- Closes #42\n\n<details><summary>Details</summary>\n\n"
    body = (IMAGE + "\n") * 3 + references + "## Description\n\n" + GUIDE
    assert preview(body) == GUIDE


def test_partial_image_preamble_keeps_a_visible_reference_and_later_source_text():
    reference = "## References\n- [Prior discussion](https://example.org/issues/9)\n"
    rest = reference + "\n## Description\n" + GUIDE + "\n" + "More context. " * 25
    assert preview(IMAGE + "\n" + rest) == rest[:400]


def test_one_character_of_prose_before_the_old_cutoff_recovers_the_rest():
    comment = "<!--" + "x" * 292 + "-->"
    assert len(comment) == 299
    assert preview(comment + GUIDE) == GUIDE


def test_generated_review_with_later_template_comments_is_not_promoted_to_body_text():
    body = (
        "<!-- review:start -->\n" + IMAGE + "\nAutomated review of the changed files.\n"
        "<!-- review:end -->\n\n<!-- Fill in the template below. -->\n" + GUIDE * 5
    )
    assert preview(body) == body[:300]


@pytest.mark.parametrize("body", [
    "See [the skill](https://example.org/SKILL.md) first. " + "More text. " * 40,
    IMAGE + " is the expected output. " + "Details. " * 45,
    "    " + IMAGE + "\n" + (IMAGE + "\n") * 3 + GUIDE,
    "```md\n" + (IMAGE + "\n") * 3 + "```\n" + GUIDE,
    "![example](" + "x" * 400,
    "<!-- " + "unclosed template " * 30,
    (IMAGE + "\n") * 3,
    "\n    " + IMAGE + "\n" + (IMAGE + "\n") * 3 + GUIDE,
    IMAGE + "\n" + GUIDE,
])
def test_visible_text_code_and_image_only_reports_keep_their_original_excerpt(body):
    assert preview(body) == body[:300]


def test_readable_intro_before_a_later_summary_keeps_its_qualifications():
    intro = "Requires a timeline with a text track.\n\n## Summary\n\n" + GUIDE
    assert preview(COMMENT + "\n" + intro) == intro


@pytest.mark.parametrize("intro", [
    "## References\n\n## Limitations\nOnly text layers are supported.\n\n## Description\n" + GUIDE,
    "## References\n\n~~~md\n## Description\nExample heading\n~~~\n" + GUIDE,
])
def test_a_later_or_quoted_heading_cannot_replace_the_intro(intro):
    assert preview(COMMENT + "\n" + intro) == intro
