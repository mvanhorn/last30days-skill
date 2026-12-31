"""Stored Reddit comment text ends at a sentence or a word, not mid-word.

Real run, 2026-11-10: comments were stored cut at 200 characters
("...thinking everyone now wants to be a progressive socialist. Th",
"...Giving it away also li") and those strings become quote lines.
"""

from unittest import mock

import pytest

from lib import reddit, reddit_arctic, reddit_shreddit, snippet

SENTENCES = (
    "The people who built these companies took real risks for decades and it paid off. "
    "A lot of the commentary pretends that never happened and that wealth simply appears. "
    "Politicians read one poll and start thinking everyone now wants to be a progressive socialist. "
    "That is not what the numbers say when you look at who actually turns out to vote in off years. "
    "Giving it away also limits what the next round of founders can raise from the same investors. "
    "None of this means the current arrangement is fair, only that the alternatives are not free."
)
RUN_ON = " ".join(["supercalifragilistic"] * 40)  # no sentence end anywhere


def test_short_text_is_returned_whole():
    assert snippet.cut_quote("  Why lie about it more?  ") == "Why lie about it more?"


def test_long_text_ends_at_a_sentence_within_the_limit():
    cut = snippet.cut_quote(SENTENCES)

    assert 200 < len(cut) <= 400
    assert cut.endswith("off years.")
    assert SENTENCES.startswith(cut)
    assert not cut.endswith("...")


@pytest.mark.parametrize(("opening", "closing"), [("«", "»"), ("‹", "›")])
def test_sentence_keeps_closing_guillemet(opening, closing):
    sentence = "Текст " * 58 + f"Автор спросил: {opening}Это точно?{closing}"
    text = sentence + " Потом добавил ещё несколько важных подробностей и пояснений"
    assert snippet.cut_quote(text) == sentence


def test_no_sentence_end_cuts_at_a_word_boundary():
    cut = snippet.cut_quote(RUN_ON)

    assert len(cut) <= 400
    assert cut.split()[-1] == "supercalifragilistic"
    assert RUN_ON[len(cut)] == " "


def test_sentence_end_far_from_the_limit_is_not_used():
    text = "Short opener. " + RUN_ON

    cut = snippet.cut_quote(text)

    assert len(cut) > 300 and cut.split()[-1] == "supercalifragilistic"


def test_long_cjk_text_ends_at_a_sentence_within_the_limit():
    text = "第一句很短。" + "中间是一大段没有任何句子结束标点的中文内容，" * 4 + "这一句在窗口尾部结束。尾巴后面还有很长的一段内容继续说下去没有停"

    cut = snippet.cut_quote(text, limit=120)

    assert cut.endswith("结束。")
    assert text.startswith(cut)
    assert len(cut) <= 120


def test_cjk_sentence_end_far_from_the_limit_is_not_used():
    text = "开头一句。" + "没有标点的中文内容，" * 30

    cut = snippet.cut_quote(text, limit=100)

    # The only 。 sits near the start, outside the sentence zone; the hard
    # cut at the limit still applies (CJK runs carry no spaces to cut at).
    assert len(cut) == 100 and text.startswith(cut)


def test_cjk_enders_without_trailing_space_cut_cleanly():
    text = "开头一句。" + "没有标点的内容，" * 8 + "短句！然后继续还有更多内容没有结束"

    cut = snippet.cut_quote(text, limit=80)

    assert cut.endswith("短句！")
    assert text.startswith(cut)
    assert len(cut) <= 80


@pytest.mark.parametrize(("opening", "closing"), [("「", "」"), ("『", "』"), ("（", "）"), ("「（", "）」")])
def test_cjk_sentence_keeps_closing_marks_that_fit(opening, closing):
    sentence = opening + "中" * 300 + "结束。" + closing
    text = sentence + "后" * 200

    assert snippet.cut_quote(text, limit=len(sentence)) == sentence


def test_cjk_ellipsis_keeps_closing_quote():
    sentence = "「" + "中" * 320 + "话还没说完……」"
    assert snippet.cut_quote(sentence + "后" * 200) == sentence


@pytest.mark.parametrize("ending", ["新工具是 Docker……」", "結束！……」"])
def test_cjk_quoted_ellipsis_after_latin_word_or_sentence_mark(ending):
    sentence = "「" + "中" * 290 + ending
    text = sentence + "下一句仍在继续解释这个例子。" * 20

    assert snippet.cut_quote(text, limit=len(sentence)) == sentence
    assert snippet.cut_quote(text, limit=len(sentence) - 1) == sentence[:-1]


def test_mid_sentence_english_ellipsis_preserves_later_words():
    opening = "word " * 64 + "Wait… maybe this sentence keeps going."
    text = opening + " " + RUN_ON

    assert snippet.cut_quote(text) == opening
    assert snippet.cut_quote(text.replace("going.", "going")).endswith("supercalifragilistic")


def test_one_unbroken_token_is_cut_hard():
    assert snippet.cut_quote("x" * 900) == "x" * 400


def test_decimal_points_and_urls_are_not_sentence_ends():
    text = ("word " * 70) + "the price moved 3.5 percent on example.com today and kept going " + ("more " * 30)

    cut = snippet.cut_quote(text)

    assert not cut.endswith("3.") and not cut.endswith("example.")


def test_shreddit_comments_are_stored_cut_cleanly():
    html = f"""
<shreddit-comment-tree-stats total-comments="1" sort="TOP"></shreddit-comment-tree-stats>
<shreddit-comment created="2026-11-09T12:45:51+0000" author="reader" thingid="t1_aaa"
  permalink="/r/elonmusk/comments/x1/comment/aaa/" score="56" depth="0">
  <div id="t1_aaa-post-rtjson-content"><div><p>{SENTENCES}</p></div></div>
</shreddit-comment>
"""
    comment = reddit_shreddit.parse_comments(html)[0]

    assert comment["excerpt"].endswith("off years.")
    assert len(comment["excerpt"]) > 200


@pytest.fixture
def _no_arctic_network():
    # Overrides conftest's stub so the real archive adapter runs (http.get mocked).
    reddit_arctic.reset_memo()
    yield
    reddit_arctic.reset_memo()


def test_arctic_comments_are_stored_cut_cleanly(_no_arctic_network):
    row = {"author": "reader", "body": SENTENCES, "score": 7,
           "permalink": "/r/elonmusk/comments/abc/x/c1/", "created_utc": 1794268800}
    with mock.patch.object(reddit_arctic.http, "get", return_value={"data": [{"kind": "t1", "data": row}]}):
        comment = reddit_arctic.fetch_post_comments("abc")[0]

    assert comment["excerpt"].endswith("off years.")


def test_scrapecreators_search_enrichment_stores_clean_excerpts():
    raw = [{"body": SENTENCES, "ups": 9, "author": f"a{i}", "permalink": f"/c{i}/"} for i in range(2)]
    items = [{"id": "R1", "url": "https://www.reddit.com/r/elonmusk/comments/abc/x/",
              "engagement": {"score": 10}}]

    with mock.patch.object(reddit, "fetch_post_comments", return_value=raw):
        out = reddit.enrich_with_comments(items, "dummy-key", budget_seconds=5)

    excerpts = [comment["excerpt"] for comment in out[0]["top_comments"]]
    assert len(excerpts) == 2 and all(text.endswith("off years.") for text in excerpts)


def test_newline_or_tab_is_a_word_boundary_too():
    # A long list pasted on separate lines: the only boundaries near the
    # limit are newlines, and the cut must not fall inside a word.
    lines = "intro words\n" + "\n".join(f"item{n:03d}" for n in range(60))
    cut = snippet.cut_quote(lines, limit=100)
    assert len(cut) <= 100
    assert cut.endswith(tuple(f"item{n:03d}" for n in range(60)))
    assert len(cut) > 80
    tabbed = "alpha\t" + "b" * 30 + "\t" + "c" * 30
    assert snippet.cut_quote(tabbed, limit=50) == "alpha\t" + "b" * 30


def test_sentence_or_word_ending_exactly_at_limit_is_preserved():
    sentence = ("word " * 79) + "ends."
    assert len(sentence) == 400
    assert snippet.cut_quote(sentence + " Trailing sentence.") == sentence

    words = ("word " * 79) + "final"
    assert len(words) == 400
    assert snippet.cut_quote(words + " trailing words") == words
