import io
import json
import os
import unittest
import urllib.error
from unittest import mock
from typing import get_args

from lib import env
from lib import providers, proxy


class ProvidersV3Tests(unittest.TestCase):
    def test_auto_prefers_gemini_with_google_key(self):
        runtime, client = providers.resolve_runtime(
            {"GOOGLE_API_KEY": "test", "LAST30DAYS_REASONING_PROVIDER": "auto"},
            depth="default",
        )
        self.assertEqual("gemini", runtime.reasoning_provider)
        self.assertEqual("gemini", client.name)
        self.assertTrue(runtime.planner_model.startswith("gemini-3.1-"))

    def test_auto_falls_back_to_openai(self):
        runtime, client = providers.resolve_runtime(
            {
                "OPENAI_API_KEY": "test-key",
                "OPENAI_AUTH_STATUS": "ok",
                "LAST30DAYS_REASONING_PROVIDER": "auto",
            },
            depth="default",
        )
        self.assertEqual("openai", runtime.reasoning_provider)

    def test_auto_falls_back_to_xai(self):
        runtime, client = providers.resolve_runtime(
            {"XAI_API_KEY": "test-key", "LAST30DAYS_REASONING_PROVIDER": "auto"},
            depth="default",
        )
        self.assertEqual("xai", runtime.reasoning_provider)

    def test_openrouter_default_reaches_chat_completions(self):
        config = {"OPENROUTER_API_KEY": "test-key", "LAST30DAYS_REASONING_PROVIDER": "openrouter"}
        expected = "google/gemini-3.1-flash-lite"
        for override in ("", "https://openrouter.ai/api/v1"):
            with self.subTest(override=override), mock.patch.dict(
                os.environ, {"OPENROUTER_BASE_URL": override}
            ):
                runtime, client = providers.resolve_runtime(config, depth="default")
                self.assertEqual(expected, runtime.planner_model)
                self.assertEqual(expected, runtime.rerank_model)
                with mock.patch.object(
                    client, "_post", return_value={"choices": [{"message": {"content": "ok"}}]}
                ) as post:
                    self.assertEqual("ok", client.generate_text(runtime.planner_model, "prompt"))
                self.assertEqual(providers.OPENROUTER_URL, post.call_args.args[0])
                self.assertEqual(expected, post.call_args.args[1]["model"])

    def test_http_200_error_takes_precedence_over_partial_provider_text(self):
        for client, stale in (
            (providers.OpenAIClient("dummy"), {"output_text": '{"queries":["stale"]}'}),
            (
                providers.OpenRouterClient("dummy"),
                {"choices": [{"message": {"content": "stale"}}]},
            ),
            (providers.AtlasCloudClient("dummy"), {}),
        ):
            with self.subTest(provider=client.name):
                response = io.BytesIO(
                    json.dumps(
                        {"error": {"message": "private detail"}, **stale}
                    ).encode()
                )
                response.status = 200
                with (
                    mock.patch.object(
                        providers.http, "_open_request", return_value=response
                    ) as send,
                    self.assertRaises(providers.http.HTTPError) as failure,
                ):
                    client.generate_text("model", "topic")
                self.assertNotIn("private detail", str(failure.exception))
                self.assertEqual(1, send.call_count)

    def test_provider_error_invalidates_token_totals_but_null_error_is_success(self):
        client = providers.OpenAIClient("dummy")
        good = {
            "error": None,
            "output_text": "ok",
            "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
        }
        with mock.patch.object(
            providers.http, "post", side_effect=[good, {"error": "denied"}, good]
        ):
            self.assertEqual("ok", client.generate_text("model", "topic"))
            self.assertEqual(8, client.total_usage["totalTokens"])
            with self.assertRaises(providers.http.HTTPError):
                client.generate_text("model", "topic")
            self.assertEqual("ok", client.generate_text("model", "topic"))
        self.assertIsNone(client.total_usage)

    def test_xindu_needs_an_explicit_selection_and_its_own_key(self):
        from lib import pipeline

        key = {"XINDU_API_KEY": "dummy-xindu"}
        selected = {"LAST30DAYS_REASONING_PROVIDER": "xindu"}
        with mock.patch.object(providers.http, "post") as post:
            self.assertIsNone(providers.resolve_runtime(key, "default")[1])
            self.assertTrue(pipeline.diagnose(key, safe=True)["local_mode"])
            for missing in (None, "   ", proxy.SENTINEL):
                config = {
                    **selected,
                    "XINDU_API_KEY": missing,
                    "OPENAI_API_KEY": "other",
                }
                with self.assertRaisesRegex(RuntimeError, "XINDU_API_KEY"):
                    providers.resolve_runtime(config, "default")
                diagnosis = pipeline.diagnose(config, safe=True)
                self.assertTrue(diagnosis["local_mode"])
                preflight = diagnosis["permission_preflight"]
                self.assertFalse(preflight["credentials"]["xindu"]["present"])
                self.assertIn("XINDU_API_KEY", " ".join(preflight["action_items"]))

            active = pipeline.diagnose({**selected, **key}, safe=True)
            self.assertFalse(active["local_mode"])
            self.assertNotIn("xindu", active["providers"])
            self.assertTrue(
                active["permission_preflight"]["credentials"]["xindu"]["present"]
            )
            self.assertNotIn("dummy-xindu", json.dumps(active))
            post.assert_not_called()

    def test_xindu_responses_planner_and_chat_rerank_share_one_usage_total(self):
        config = {
            "LAST30DAYS_REASONING_PROVIDER": "xindu",
            "XINDU_API_KEY": "dummy-xindu",
            "LAST30DAYS_RERANK_MODEL": "claude-opus-5-6",
        }
        runtime, client = providers.resolve_runtime(config, "deep")
        self.assertEqual(providers.mock_runtime(config, "deep"), runtime)
        self.assertEqual("gpt-6.3-astra", runtime.planner_model)
        self.assertEqual("claude-opus-5-6", runtime.rerank_model)
        replies = [
            {
                "output": [
                    {
                        "content": [
                            {"type": "output_text", "text": '{"queries":["one"]}'}
                        ]
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 2},
            },
            {
                "choices": [{"message": {"content": '{"scores":[1]}'}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
        ]
        with (
            mock.patch.dict(os.environ, {"XINDU_BASE_URL": ""}),
            mock.patch.object(providers.http, "post", side_effect=replies) as post,
        ):
            self.assertEqual(
                {"queries": ["one"]},
                client.generate_json(runtime.planner_model, "plan"),
            )
            self.assertEqual(
                {"scores": [1]}, client.generate_json(runtime.rerank_model, "rank")
            )
        plan, rank = post.call_args_list
        self.assertEqual("https://xindu.xyz/v1/responses", plan.args[0])
        self.assertEqual(
            {"model": "gpt-6.3-astra", "input": "plan", "store": False}, plan.args[1]
        )
        self.assertEqual("https://xindu.xyz/v1/chat/completions", rank.args[0])
        self.assertEqual("claude-opus-5-6", rank.args[1]["model"])
        self.assertEqual(
            [{"role": "user", "content": "rank"}], rank.args[1]["messages"]
        )
        for call in (plan, rank):
            self.assertEqual(
                "Bearer dummy-xindu", call.kwargs["headers"]["Authorization"]
            )
            self.assertEqual("xindu", call.kwargs["usage_provider"])
        self.assertEqual(
            {"calls": 2, "promptTokens": 17, "completionTokens": 5, "totalTokens": 22},
            client.total_usage,
        )

    def test_xindu_model_pin_retains_gateway_prefix_and_query(self):
        config = {
            "LAST30DAYS_REASONING_PROVIDER": "xindu",
            "XINDU_API_KEY": "dummy-xindu",
            "LAST30DAYS_PLANNER_MODEL": "gemini-4-argon",
        }
        runtime, client = providers.resolve_runtime(config, "default")
        with (
            mock.patch.dict(
                os.environ,
                {"XINDU_BASE_URL": "http://127.0.0.1:8888/team/v1/?version=1"},
            ),
            mock.patch.object(
                providers.http,
                "post",
                return_value={"choices": [{"message": {"content": "ok"}}]},
            ) as post,
        ):
            self.assertEqual("ok", client.generate_text(runtime.planner_model, "topic"))
        self.assertEqual(
            "http://127.0.0.1:8888/team/v1/chat/completions?version=1",
            post.call_args.args[0],
        )
        self.assertEqual("gemini-4-argon", post.call_args.args[1]["model"])
        self.assertTrue(post.call_args.kwargs["bypass_proxy"])

    def test_atlascloud_default_reaches_chat_completions(self):
        config = {"ATLASCLOUD_API_KEY": "test-key", "LAST30DAYS_REASONING_PROVIDER": "atlascloud"}
        with mock.patch.dict(os.environ, {"ATLASCLOUD_BASE_URL": ""}):
            runtime, client = providers.resolve_runtime(config, depth="default")
            self.assertEqual("atlascloud", runtime.reasoning_provider)
            self.assertEqual(providers.ATLASCLOUD_DEFAULT, runtime.planner_model)
            self.assertEqual(providers.ATLASCLOUD_DEFAULT, runtime.rerank_model)
            with mock.patch.object(
                client, "_post", return_value={"choices": [{"message": {"content": "ok"}}]}
            ) as post:
                self.assertEqual("ok", client.generate_text(runtime.planner_model, "prompt"))
        self.assertEqual("https://api.atlascloud.ai/v1/chat/completions", post.call_args.args[0])
        self.assertEqual("deepseek-ai/deepseek-v4-flash", post.call_args.args[1]["model"])
        self.assertEqual("Bearer test-key", post.call_args.kwargs["headers"]["Authorization"])

    def test_atlascloud_missing_key_is_an_error(self):
        with self.assertRaises(RuntimeError):
            providers.resolve_runtime({"LAST30DAYS_REASONING_PROVIDER": "atlascloud"}, depth="default")

    def test_auto_ignores_atlascloud_key(self):
        key = {"ATLASCLOUD_API_KEY": "test-key"}
        runtime, _ = providers.resolve_runtime(
            {**key, "LAST30DAYS_REASONING_PROVIDER": "auto"},
            depth="default",
        )
        self.assertEqual("local", runtime.reasoning_provider)
        for credentials, expected in (
            ({"OPENROUTER_API_KEY": "test-or"}, "openrouter"),
            ({"XAI_API_KEY": proxy.SENTINEL}, "xai"),
        ):
            with self.subTest(provider=expected):
                runtime, _ = providers.resolve_runtime({**key, **credentials}, depth="default")
                self.assertEqual(expected, runtime.reasoning_provider)

    def test_openrouter_preserves_custom_gateway_defaults_and_explicit_pins(self):
        config = {"OPENROUTER_API_KEY": "test-key", "LAST30DAYS_REASONING_PROVIDER": "openrouter"}
        with mock.patch.dict(os.environ, {"OPENROUTER_BASE_URL": "https://gateway.test/v1"}):
            runtime, _ = providers.resolve_runtime(config, depth="default")
        self.assertEqual("google/gemini-3.1-flash-lite-preview", runtime.planner_model)
        self.assertEqual(runtime.planner_model, runtime.rerank_model)

        with mock.patch.dict(os.environ, {"OPENROUTER_BASE_URL": ""}):
            runtime, _ = providers.resolve_runtime(
                {
                    **config,
                    "LAST30DAYS_PLANNER_MODEL": "user/planner",
                    "LAST30DAYS_RERANK_MODEL": "user/reranker",
                },
                depth="default",
            )
        self.assertEqual("user/planner", runtime.planner_model)
        self.assertEqual("user/reranker", runtime.rerank_model)

    def test_auto_returns_local_runtime_when_no_keys(self):
        runtime, client = providers.resolve_runtime(
            {"LAST30DAYS_REASONING_PROVIDER": "auto"},
            depth="default",
        )
        self.assertEqual("local", runtime.reasoning_provider)
        self.assertEqual("deterministic", runtime.planner_model)
        self.assertEqual("local-score", runtime.rerank_model)
        self.assertIsNone(client)

    def test_explicit_local_forces_local_runtime_even_with_keys(self):
        runtime, client = providers.resolve_runtime(
            {
                "GOOGLE_API_KEY": "test-google",
                "OPENAI_API_KEY": "test-openai",
                "OPENAI_AUTH_STATUS": "ok",
                "XAI_API_KEY": "test-xai",
                "OPENROUTER_API_KEY": "test-or",
                "LAST30DAYS_REASONING_PROVIDER": "local",
            },
            depth="default",
        )
        self.assertEqual("local", runtime.reasoning_provider)
        self.assertEqual("deterministic", runtime.planner_model)
        self.assertEqual("local-score", runtime.rerank_model)
        self.assertIsNone(client)

    def test_explicit_off_and_none_force_local_runtime(self):
        for provider_val in ("off", "none", " LOCAL ", " Off "):
            runtime, client = providers.resolve_runtime(
                {
                    "GOOGLE_API_KEY": "test-google",
                    "LAST30DAYS_REASONING_PROVIDER": provider_val,
                },
                depth="default",
            )
            self.assertEqual("local", runtime.reasoning_provider)
            self.assertEqual("deterministic", runtime.planner_model)
            self.assertEqual("local-score", runtime.rerank_model)
            self.assertIsNone(client)

    def test_mock_runtime_supports_local_and_off(self):
        for provider_val in ("local", "off", "none"):
            runtime = providers.mock_runtime(
                {"LAST30DAYS_REASONING_PROVIDER": provider_val},
                depth="default",
            )
            self.assertEqual("local", runtime.reasoning_provider)
            self.assertEqual("deterministic", runtime.planner_model)
            self.assertEqual("local-score", runtime.rerank_model)

    def test_pipeline_diagnose_reports_local_mode_when_forced_local(self):
        from lib import pipeline
        res = pipeline.diagnose(
            {"GOOGLE_API_KEY": "test", "LAST30DAYS_REASONING_PROVIDER": "local"}
        )
        self.assertTrue(res["local_mode"])
        self.assertEqual("local", res["reasoning_provider"])

    def test_pipeline_diagnose_uses_atlascloud_only_when_selected_and_keyed(self):
        from lib import pipeline

        key = {"ATLASCLOUD_API_KEY": "test-key"}
        self.assertTrue(pipeline.diagnose(key, safe=True)["local_mode"])
        selected = {"LAST30DAYS_REASONING_PROVIDER": "atlascloud"}
        missing = pipeline.diagnose({**selected, "OPENROUTER_API_KEY": "test-or"}, safe=True)
        self.assertTrue(missing["local_mode"])
        self.assertIn("ATLASCLOUD_API_KEY", " ".join(missing["permission_preflight"]["action_items"]))
        active = pipeline.diagnose({**selected, **key}, safe=True)
        self.assertFalse(active["local_mode"])
        self.assertEqual("atlascloud", active["reasoning_provider"])

    def test_explicit_gemini_without_key_still_raises(self):
        with self.assertRaises(RuntimeError):
            providers.resolve_runtime(
                {"LAST30DAYS_REASONING_PROVIDER": "gemini"},
                depth="default",
            )

    def test_explicit_openai_without_key_still_raises(self):
        with self.assertRaises(RuntimeError):
            providers.resolve_runtime(
                {"LAST30DAYS_REASONING_PROVIDER": "openai"},
                depth="default",
            )

    def test_explicit_xai_without_key_still_raises(self):
        with self.assertRaises(RuntimeError):
            providers.resolve_runtime(
                {"LAST30DAYS_REASONING_PROVIDER": "xai"},
                depth="default",
            )

    def test_codex_auth_is_not_supported_as_openai_provider_auth(self):
        self.assertNotIn("codex", get_args(env.AuthSource))
        self.assertFalse(hasattr(env, "AUTH_SOURCE_CODEX"))

    def test_openai_provider_has_no_chatgpt_backend_route(self):
        self.assertFalse(hasattr(providers, "CODEX_RESPONSES_URL"))
        with self.assertRaises(TypeError):
            providers.OpenAIClient("token", "codex", "acct")


class TestExtractJson(unittest.TestCase):
    def test_direct_json(self):
        result = providers.extract_json('{"scores": [1, 2]}')
        self.assertEqual(result, {"scores": [1, 2]})

    def test_json_in_markdown_fences(self):
        text = '```json\n{"scores": [1, 2]}\n```'
        result = providers.extract_json(text)
        self.assertEqual(result, {"scores": [1, 2]})

    def test_json_with_surrounding_text(self):
        text = 'Here is the result:\n{"scores": [1]}\nDone.'
        result = providers.extract_json(text)
        self.assertEqual(result, {"scores": [1]})

    def test_empty_text_raises(self):
        with self.assertRaises(ValueError):
            providers.extract_json("")

    def test_no_json_raises(self):
        with self.assertRaises(json.JSONDecodeError):
            providers.extract_json("no json here at all")

    def test_valid_json_that_is_not_an_object_raises_value_error(self):
        # Gemini's JSON mode allows a top-level array; a model that answers
        # with a bare list (or null/number/string) must raise ValueError, which
        # the planner and reranker catch to fall back, rather than return a
        # non-dict that later blows up on `.get(...)`.
        for text in (
            '[{"candidate_id": "c1", "relevance": 80}]',
            "null",
            "42",
            '"just a string"',
        ):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    providers.extract_json(text)


class GenerateJsonNonObjectFallbackTests(unittest.TestCase):
    """A non-object JSON reply goes through the real generate_json path and
    lands in the callers' existing fallback, instead of crashing the run."""

    class _TextStub(providers.ReasoningClient):
        name = "stub"

        def __init__(self, text):
            super().__init__()
            self.text = text

        def generate_text(self, model, prompt, *, tools=None, response_mime_type=None):
            return self.text

    def test_planner_falls_back_on_top_level_array(self):
        import contextlib
        from lib import planner

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            plan = planner.plan_query(
                topic="Ghostty terminal tips",
                available_sources=["reddit", "x"],
                requested_sources=None,
                depth="default",
                provider=self._TextStub('[{"intent": "how_to", "subqueries": []}]'),
                model="m",
            )
        self.assertIn("LLM planning failed", buf.getvalue())
        self.assertTrue(plan.subqueries)


class TestExtractOpenAIText(unittest.TestCase):
    def test_output_text_field(self):
        self.assertEqual("hello", providers.extract_openai_text({"output_text": "hello"}))

    def test_choices_message_content(self):
        payload = {"choices": [{"message": {"content": "world"}}]}
        self.assertEqual("world", providers.extract_openai_text(payload))

    def test_output_list_text(self):
        payload = {"output": [{"text": "foo"}]}
        self.assertEqual("foo", providers.extract_openai_text(payload))

    def test_output_content_output_text_type(self):
        payload = {"output": [{"content": [{"type": "output_text", "text": "bar"}]}]}
        self.assertEqual("bar", providers.extract_openai_text(payload))

    def test_output_string_item(self):
        payload = {"output": ["direct string"]}
        self.assertEqual("direct string", providers.extract_openai_text(payload))

    def test_empty_payload_returns_empty(self):
        self.assertEqual("", providers.extract_openai_text({}))


class TestExtractGeminiText(unittest.TestCase):
    def test_standard_response(self):
        payload = {"candidates": [{"content": {"parts": [{"text": "gemini says"}]}}]}
        self.assertEqual("gemini says", providers.extract_gemini_text(payload))

    def test_empty_candidates(self):
        self.assertEqual("", providers.extract_gemini_text({"candidates": []}))

    def test_empty_payload(self):
        self.assertEqual("", providers.extract_gemini_text({}))


if __name__ == "__main__":
    unittest.main()


class ResolveEndpointTests(unittest.TestCase):
    """``*_BASE_URL`` accepts an API root as well as a full endpoint URL."""

    def _resolve(self, value, env_var="OPENAI_BASE_URL", default=None):
        default = default or providers.OPENAI_RESPONSES_URL
        patched = {} if value is None else {env_var: value}
        with mock.patch.dict(os.environ, patched, clear=True):
            return providers.resolve_endpoint(env_var, default)

    def test_unset_uses_default_endpoint(self):
        self.assertEqual(providers.OPENAI_RESPONSES_URL, self._resolve(None))

    def test_blank_value_uses_default_endpoint(self):
        self.assertEqual(providers.OPENAI_RESPONSES_URL, self._resolve("   "))

    def test_api_root_gets_endpoint_path_appended(self):
        self.assertEqual(
            "https://example.test/v1/responses",
            self._resolve("https://example.test/v1"),
        )

    def test_trailing_slash_is_normalised(self):
        self.assertEqual(
            "https://example.test/v1/responses",
            self._resolve("https://example.test/v1/"),
        )

    def test_full_endpoint_url_is_preserved(self):
        self.assertEqual(
            "https://example.test/v1/responses",
            self._resolve("https://example.test/v1/responses"),
        )

    def test_full_endpoint_query_string_is_preserved(self):
        endpoint = "https://example.test/v1/responses?tenant=acme"
        self.assertEqual(endpoint, self._resolve(endpoint))

    def test_custom_gateway_route_is_preserved(self):
        endpoint = "https://example.test/proxy?tenant=acme"
        self.assertEqual(endpoint, self._resolve(endpoint))

    def test_api_root_query_string_stays_after_appended_path(self):
        self.assertEqual(
            "https://example.test/v1/responses?tenant=acme",
            self._resolve("https://example.test/v1?tenant=acme"),
        )

    def test_openrouter_uses_chat_completions_path(self):
        self.assertEqual(
            "https://example.test/api/v1/chat/completions",
            self._resolve(
                "https://example.test/api/v1",
                env_var="OPENROUTER_BASE_URL",
                default=providers.OPENROUTER_URL,
            ),
        )

    def test_atlascloud_uses_chat_completions_path(self):
        self.assertEqual(
            "https://example.test/v1/chat/completions",
            self._resolve(
                "https://example.test/v1",
                env_var="ATLASCLOUD_BASE_URL",
                default=providers.ATLASCLOUD_URL,
            ),
        )

    def test_openrouter_full_endpoint_url_is_preserved(self):
        self.assertEqual(
            "https://example.test/api/v1/chat/completions",
            self._resolve(
                "https://example.test/api/v1/chat/completions",
                env_var="OPENROUTER_BASE_URL",
                default=providers.OPENROUTER_URL,
            ),
        )


class TestProviderUsage(unittest.TestCase):
    def test_successful_http_request_reports_usage(self):
        client = providers.OpenAIClient("dummy")
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = json.dumps({
            "output_text": "ok",
            "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
        }).encode("utf-8")
        with mock.patch.object(providers.http.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertEqual("ok", client.generate_text("model", "prompt"))
        self.assertEqual(1, urlopen.call_count)
        self.assertEqual(
            {"calls": 1, "promptTokens": 5, "completionTokens": 3, "totalTokens": 8},
            client.total_usage,
        )

    def test_failed_request_makes_later_usage_incomplete(self):
        client = providers.OpenAIClient("dummy")
        response = {
            "output_text": "ok",
            "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
        }
        with mock.patch.object(
            providers.http, "post",
            side_effect=[response, providers.http.HTTPError("timed out"), response],
        ):
            self.assertEqual("ok", client.generate_text("model", "prompt"))
            with self.assertRaises(providers.http.HTTPError):
                client.generate_text("model", "prompt")
            self.assertEqual("ok", client.generate_text("model", "prompt"))
        self.assertIsNone(client.total_usage)

    def test_hidden_http_retry_makes_usage_incomplete(self):
        client = providers.OpenAIClient("dummy")
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = json.dumps({
            "output_text": "ok",
            "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
        }).encode("utf-8")
        failed_attempt = urllib.error.HTTPError(
            providers.OPENAI_RESPONSES_URL, 500, "server error", {}, io.BytesIO(b"{}"),
        )
        with mock.patch.object(providers.http.urllib.request, "urlopen", side_effect=[failed_attempt, response]) as urlopen:
            with mock.patch.object(providers.http.time, "sleep"):
                self.assertEqual("ok", client.generate_text("model", "prompt"))
        self.assertEqual(2, urlopen.call_count)
        self.assertIsNone(client.total_usage)

    def test_gemini_counts_all_calls_including_thought_tokens(self):
        client = providers.GeminiClient("dummy-key")
        responses = [
            {
                "candidates": [{"content": {"parts": [{"text": "first"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 4,
                    "thoughtsTokenCount": 6,
                    "totalTokenCount": 20,
                },
            },
            {
                "candidates": [{"content": {"parts": [{"text": "second"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 7,
                    "candidatesTokenCount": 3,
                    "totalTokenCount": 10,
                },
            },
        ]
        with mock.patch.object(providers.http, "post", side_effect=responses):
            self.assertEqual("first", client.generate_text("model", "prompt"))
            self.assertEqual("second", client.generate_text("model", "prompt"))
        self.assertEqual(
            {"calls": 2, "promptTokens": 17, "completionTokens": 13, "totalTokens": 30},
            client.total_usage,
        )

    def test_non_gemini_providers_capture_response_usage(self):
        cases = [
            (providers.OpenAIClient("dummy"), {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}),
            (providers.XAIClient("dummy"), {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}),
            (providers.OpenRouterClient("dummy"), {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}),
            (providers.AtlasCloudClient("dummy"), {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}),
        ]
        for client, usage in cases:
            with self.subTest(provider=client.name):
                with mock.patch.object(providers.http, "post", return_value={"output_text": "ok", "usage": usage}):
                    self.assertEqual("ok", client.generate_text("model", "prompt"))
                self.assertEqual(
                    {"calls": 1, "promptTokens": 11, "completionTokens": 7, "totalTokens": 18},
                    client.total_usage,
                )

    def test_missing_usage_never_exports_a_partial_or_false_zero_total(self):
        client = providers.OpenAIClient("dummy")
        responses = [
            {"output_text": "first", "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}},
            {"output_text": "second"},
        ]
        with mock.patch.object(providers.http, "post", side_effect=responses):
            client.generate_text("model", "prompt")
            client.generate_text("model", "prompt")
        self.assertIsNone(client.total_usage)

    def test_missing_usage_is_null_for_each_provider(self):
        clients_and_responses = [
            (providers.GeminiClient("dummy"), {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}),
            (providers.OpenAIClient("dummy"), {"output_text": "ok"}),
            (providers.XAIClient("dummy"), {"output_text": "ok"}),
            (providers.OpenRouterClient("dummy"), {"output_text": "ok"}),
        ]
        for client, response in clients_and_responses:
            with self.subTest(provider=client.name):
                with mock.patch.object(providers.http, "post", return_value=response):
                    self.assertEqual("ok", client.generate_text("model", "prompt"))
                self.assertIsNone(client.total_usage)

    def test_reported_zero_usage_is_not_treated_as_missing(self):
        client = providers.OpenRouterClient("dummy")
        response = {
            "output_text": "cached",
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        with mock.patch.object(providers.http, "post", return_value=response):
            self.assertEqual("cached", client.generate_text("model", "prompt"))
        self.assertEqual(
            {"calls": 1, "promptTokens": 0, "completionTokens": 0, "totalTokens": 0},
            client.total_usage,
        )

    def test_xai_reported_total_includes_reasoning_tokens(self):
        client = providers.XAIClient("dummy")
        response = {
            "output_text": "ok",
            "usage": {"prompt_tokens": 32, "completion_tokens": 9, "total_tokens": 151},
        }
        with mock.patch.object(providers.http, "post", return_value=response):
            client.generate_text("model", "prompt")
        self.assertEqual(
            {"calls": 1, "promptTokens": 32, "completionTokens": 119, "totalTokens": 151},
            client.total_usage,
        )

    def test_xai_responses_usage_uses_input_and_output_token_keys(self):
        client = providers.XAIClient("dummy")
        response = {
            "output_text": "ok",
            "usage": {"input_tokens": 131, "output_tokens": 624, "total_tokens": 755},
        }
        with mock.patch.object(providers.http, "post", return_value=response):
            client.generate_text("model", "prompt")
        self.assertEqual(
            {"calls": 1, "promptTokens": 131, "completionTokens": 624, "totalTokens": 755},
            client.total_usage,
        )

    def test_inconsistent_provider_total_is_unavailable(self):
        client = providers.OpenRouterClient("dummy")
        response = {
            "output_text": "ok",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 12},
        }
        with mock.patch.object(providers.http, "post", return_value=response):
            client.generate_text("model", "prompt")
        self.assertIsNone(client.total_usage)

    def test_stale_non_gemini_pin_falls_back_to_default_on_gemini(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            runtime = providers.mock_runtime(
                {"LAST30DAYS_PLANNER_MODEL": "grok-4.20-0309-non-reasoning"},
                depth="default",
            )
        self.assertEqual(providers.GEMINI_FLASH_LITE, runtime.planner_model)
        self.assertEqual(providers.GEMINI_FLASH_LITE, runtime.rerank_model)
        self.assertIn("grok-4.20-0309-non-reasoning", stderr.getvalue())
        self.assertIn(f"using {providers.GEMINI_FLASH_LITE}", stderr.getvalue())

    def test_stale_rerank_pin_falls_back_to_default_on_gemini(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            runtime = providers.mock_runtime(
                {"LAST30DAYS_RERANK_MODEL": "gemini-2.5-flash"},
                depth="default",
            )
        self.assertEqual(providers.GEMINI_FLASH_LITE, runtime.rerank_model)
        self.assertIn("gemini-2.5-flash", stderr.getvalue())
        self.assertIn(f"using {providers.GEMINI_FLASH_LITE}", stderr.getvalue())

    def test_newer_gemini_pins_are_accepted(self):
        for model in ("gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-4-hydrogen", "gemini-10-pro"):
            runtime = providers.mock_runtime(
                {"LAST30DAYS_PLANNER_MODEL": model, "LAST30DAYS_RERANK_MODEL": model},
                depth="default",
            )
            self.assertEqual(model, runtime.planner_model)
            self.assertEqual(model, runtime.rerank_model)
