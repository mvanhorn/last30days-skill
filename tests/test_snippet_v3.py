import unittest

from lib import schema, snippet


def make_item(**overrides):
    payload = {
        "item_id": "i1",
        "source": "grounding",
        "title": "OpenClaw comparison guide",
        "body": "",
        "url": "https://example.com",
        "snippet": "",
    }
    payload.update(overrides)
    return schema.SourceItem(**payload)


class SnippetV3Tests(unittest.TestCase):
    def test_truncate_words_preserves_short_text_and_truncates_long_text(self):
        self.assertEqual("short text", snippet._truncate_words("short text", 5))
        self.assertEqual("one two three...", snippet._truncate_words("one two three four", 3))

    def test_windows_handles_empty_short_and_overlapping_inputs(self):
        self.assertEqual([], snippet._windows([], size=5, overlap=2))
        self.assertEqual(["one two"], snippet._windows(["one", "two"], size=5, overlap=2))
        self.assertEqual(
            ["one two three", "two three four", "three four five"],
            snippet._windows(["one", "two", "three", "four", "five"], size=3, overlap=2),
        )

    def test_windows_cover_every_word_without_a_fragment_of_the_previous_window(self):
        for count in range(1, 400):
            words = [str(index) for index in range(count)]
            windows = [window.split() for window in snippet._windows(words, size=110, overlap=30)]
            with self.subTest(count=count):
                self.assertEqual(set(words), {word for window in windows for word in window})
                for previous, current in zip(windows, windows[1:]):
                    self.assertFalse(set(current) <= set(previous))

    def test_extract_best_snippet_keeps_context_when_the_body_ends_on_a_query_word(self):
        words = ("notes from a week of testing the editor on a large repo " * 20).split()[:161]
        words[40] = words[-1] = "Cursor"
        result = snippet.extract_best_snippet(make_item(body=" ".join(words)), "Cursor price increase")
        self.assertIn("Cursor", result)
        self.assertGreater(len(result.split()), 30)

    def test_extract_best_snippet_keeps_context_when_unspaced_body_ends_on_query(self):
        cases = (
            ("房间" * 160 + "量子", "量子 芯片 价格", "量子"),
            ("資料" * 160 + "試験", "試験 結果 公開", "試験"),
        )
        for body, query, match in cases:
            with self.subTest(query=query):
                result = snippet.extract_best_snippet(make_item(body=body), query)
                self.assertIn(match, result)
                self.assertIn(result, body)
                self.assertGreater(len(result), 60)

    def test_extract_best_snippet_prefers_existing_snippet(self):
        item = make_item(snippet="existing evidence window " * 20)
        result = snippet.extract_best_snippet(item, "ignored", max_words=5)
        self.assertEqual("existing evidence window existing evidence...", result)

    def test_extract_best_snippet_falls_back_to_title_when_body_missing(self):
        item = make_item(title="OpenClaw vs NanoClaw", body="")
        self.assertEqual("OpenClaw vs NanoClaw", snippet.extract_best_snippet(item, "openclaw"))

    def test_extract_best_snippet_selects_best_matching_body_window(self):
        body = " ".join(
            [
                "generic filler words" for _ in range(40)
            ]
            + [
                "openclaw nanoclaw ironclaw comparison details" for _ in range(15)
            ]
            + [
                "more generic filler words" for _ in range(40)
            ]
        )
        item = make_item(body=body)
        result = snippet.extract_best_snippet(item, "openclaw nanoclaw ironclaw", max_words=20)
        self.assertIn("openclaw nanoclaw ironclaw", result)

    def test_extract_best_snippet_selects_matching_window_in_unspaced_text(self):
        cases = {
            "量子芯片": ("食堂从下周起增加素食窗口，停车场需要提前登记。", "量子芯片的测试在周五完成。"),
            "エンジン": ("食堂は来週から新しい献立を始めます。", "新しいエンジンの試験が終わった。"),
        }
        for query, (filler, match) in cases.items():
            with self.subTest(query=query):
                body = filler * 40 + match + filler * 40
                result = snippet.extract_best_snippet(make_item(body=body), query)
                self.assertIn(match, result)
                self.assertLess(len(result), 300)
                self.assertIn(result.removesuffix("..."), body)

    def test_extract_best_snippet_finds_one_character_query_in_unspaced_text(self):
        body = "食堂从下周起增加素食窗口，停车场需要提前登记。" * 40 + "癌症筛查项目下周启动。"
        for query in ("癌", "癌 肺"):
            with self.subTest(query=query):
                self.assertIn("癌症筛查", snippet.extract_best_snippet(make_item(body=body), query))

    def test_truncate_words_limits_unspaced_text(self):
        self.assertEqual("量子芯片", snippet._truncate_words("量子芯片", 2))
        self.assertEqual("量子芯片...", snippet._truncate_words("量子芯片的测试", 2))
        self.assertEqual("新的 GPU 芯片，...", snippet._truncate_words("新的 GPU\n芯片，很快", 3))

    def test_truncate_words_keeps_counting_spaced_korean_by_word(self):
        text = "사용자들은 금리가 낮고 송금은 빠르다고 말한다"
        self.assertEqual(text, snippet._truncate_words(text, 6))
        self.assertEqual("사용자들은 금리가 낮고...", snippet._truncate_words(text, 3))

if __name__ == "__main__":
    unittest.main()
