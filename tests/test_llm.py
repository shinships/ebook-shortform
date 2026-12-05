import contextlib
import importlib.util
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
LLM_PATH = ROOT / "src" / "ebook_translator" / "core" / "llm.py"
SPEC = importlib.util.spec_from_file_location("ebook_shortform_candidate_llm", LLM_PATH)
assert SPEC is not None and SPEC.loader is not None
llm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(llm)


class FakeAPIError(Exception):
    def __init__(self, status_code=None):
        super().__init__(f"fake status {status_code}")
        self.status_code = status_code


class FakeRateLimitError(FakeAPIError):
    pass


class FakeCompletions:
    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.behavior(kwargs)
        if isinstance(result, BaseException):
            raise result
        return result


class FakeOpenAIClient:
    behavior = None
    last = None

    def __init__(self, *, api_key, base_url):
        self.api_key = api_key
        self.base_url = base_url
        self.chat = types.SimpleNamespace(
            completions=FakeCompletions(type(self).behavior)
        )
        type(self).last = self


def fake_openai_module():
    module = types.ModuleType("openai")
    module.APIError = FakeAPIError
    module.RateLimitError = FakeRateLimitError
    module.OpenAI = FakeOpenAIClient
    return module


def response(text="ok", prompt_tokens=3, completion_tokens=2):
    return types.SimpleNamespace(
        usage=types.SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        ),
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=text))],
    )


class AICoworkerProxyTests(unittest.TestCase):
    def setUp(self):
        self.openai_module = fake_openai_module()
        self.openai_patch = patch.dict(sys.modules, {"openai": self.openai_module})
        self.openai_patch.start()
        self.addCleanup(self.openai_patch.stop)
        self.env = {
            "LLM_PROVIDER": "aicoworker",
            "LLM_MODEL": "primary-model",
            "AICOWORKER_LLM_API_KEY": "unit-test-key",
            "AICOWORKER_LLM_BASE_URL": "http://127.0.0.1:23334/v1",
            "AICOWORKER_LLM_FALLBACK_MODELS": "fallback-a, fallback-b",
        }

    def make_client(self, behavior):
        FakeOpenAIClient.behavior = behavior
        with patch.dict(os.environ, self.env, clear=True):
            return llm.LLMClient()

    def test_init_uses_explicit_provider_and_environment_configuration(self):
        FakeOpenAIClient.behavior = lambda kwargs: response()
        stderr = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(llm, "_load_env_file") as load_env:
                with contextlib.redirect_stderr(stderr):
                    client = llm.LLMClient()

        self.assertEqual(client.provider, "aicoworker")
        self.assertEqual(client.model, "primary-model")
        self.assertEqual(client._aicoworker_fallback_models, ("fallback-a", "fallback-b"))
        self.assertEqual(FakeOpenAIClient.last.base_url, self.env["AICOWORKER_LLM_BASE_URL"])
        load_env.assert_not_called()
        self.assertNotIn(self.env["AICOWORKER_LLM_API_KEY"], stderr.getvalue())

    def test_retries_rate_limit_and_server_error_without_network(self):
        attempts = {"count": 0}

        def behavior(kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                return FakeRateLimitError(429)
            if attempts["count"] == 2:
                return FakeAPIError(503)
            return response("retried")

        client = self.make_client(behavior)
        with patch.object(llm, "MAX_RETRIES", 3), patch.object(llm.time, "sleep") as sleep:
            result = client.complete("system", [{"role": "user", "content": "hello"}])

        self.assertEqual(result, "retried")
        self.assertEqual(attempts["count"], 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5.0, 10.0])
        self.assertEqual(client.total_tokens, 5)

    def test_rotates_fallback_and_resets_order_for_each_complete(self):
        calls = []

        def behavior(kwargs):
            calls.append(kwargs["model"])
            if kwargs["model"] == "primary-model":
                return FakeRateLimitError(429)
            return response("fallback")

        client = self.make_client(behavior)
        with patch.object(llm, "MAX_RETRIES", 2), patch.object(llm.time, "sleep"):
            self.assertEqual(
                client.complete("system", [{"role": "user", "content": "one"}]),
                "fallback",
            )
            self.assertEqual(
                client.complete("system", [{"role": "user", "content": "two"}]),
                "fallback",
            )

        self.assertEqual(
            calls,
            [
                "primary-model",
                "primary-model",
                "fallback-a",
                "primary-model",
                "primary-model",
                "fallback-a",
            ],
        )
        self.assertEqual(client._aicoworker_fallback_models, ("fallback-a", "fallback-b"))

    def test_does_not_retry_permanent_4xx_or_fallback(self):
        def behavior(kwargs):
            return FakeAPIError(401)

        client = self.make_client(behavior)
        with patch.object(llm, "MAX_RETRIES", 3), patch.object(llm.time, "sleep") as sleep:
            with self.assertRaises(FakeAPIError):
                client.complete("system", [{"role": "user", "content": "hello"}])

        self.assertEqual(FakeOpenAIClient.last.chat.completions.calls[0]["model"], "primary-model")
        self.assertEqual(len(FakeOpenAIClient.last.chat.completions.calls), 1)
        sleep.assert_not_called()

    def test_reuses_openai_message_conversion_and_json_mode(self):
        captured = {}

        def behavior(kwargs):
            captured.update(kwargs)
            return response("json")

        client = self.make_client(behavior)
        result = client.complete(
            "system prompt",
            [
                {"role": "user", "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image", "source": {
                        "media_type": "image/png", "data": "AQI="
                    }},
                ]},
                {"role": "assistant", "content": "prior"},
            ],
            max_tokens=123,
            json_mode=True,
        )

        self.assertEqual(result, "json")
        self.assertEqual(captured["model"], "primary-model")
        self.assertEqual(captured["max_tokens"], 123)
        self.assertEqual(captured["response_format"], {"type": "json_object"})
        self.assertEqual(captured["messages"][0], {"role": "system", "content": "system prompt"})
        self.assertEqual(
            captured["messages"][1]["content"][1],
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,AQI="},
            },
        )


def truncated_response(text="cut", finish_reason="length"):
    resp = response(text)
    resp.choices[0].finish_reason = finish_reason
    return resp


class TruncationTests(unittest.TestCase):
    # Mượn setUp/make_client của proxy để có client OpenAI giả, không chạy lại test của nó.
    setUp = AICoworkerProxyTests.setUp
    make_client = AICoworkerProxyTests.make_client

    def test_retries_once_with_double_tokens_when_truncated(self):
        seen = []

        def behavior(kwargs):
            seen.append(kwargs["max_tokens"])
            if len(seen) == 1:
                return truncated_response("half")
            return truncated_response("full", finish_reason="stop")

        client = self.make_client(behavior)
        with contextlib.redirect_stderr(io.StringIO()):
            result = client.complete("s", [{"role": "user", "content": "x"}], max_tokens=1000)

        self.assertEqual(result, "full")
        self.assertEqual(seen, [1000, 2000])
        self.assertFalse(client.last_truncated)

    def test_json_still_truncated_raises(self):
        client = self.make_client(lambda kwargs: truncated_response('{"a": '))
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(llm.LLMTruncatedError):
                client.complete("s", [{"role": "user", "content": "x"}], max_tokens=10, json_mode=True)

    def test_plain_text_still_truncated_returns_partial(self):
        client = self.make_client(lambda kwargs: truncated_response("partial"))
        with contextlib.redirect_stderr(io.StringIO()):
            result = client.complete("s", [{"role": "user", "content": "x"}], max_tokens=10)
        self.assertEqual(result, "partial")
        self.assertTrue(client.last_truncated)

    def test_temperature_is_forwarded(self):
        captured = {}

        def behavior(kwargs):
            captured.update(kwargs)
            return response("ok")

        client = self.make_client(behavior)
        client.complete("s", [{"role": "user", "content": "x"}], temperature=0.3)
        self.assertEqual(captured["temperature"], 0.3)

    def test_gemini_finish_reason_detection(self):
        reason = types.SimpleNamespace(name="MAX_TOKENS")
        resp = types.SimpleNamespace(candidates=[types.SimpleNamespace(finish_reason=reason)])
        self.assertTrue(llm._gemini_truncated(resp))
        resp.candidates[0].finish_reason = types.SimpleNamespace(name="STOP")
        self.assertFalse(llm._gemini_truncated(resp))
        self.assertFalse(llm._gemini_truncated(types.SimpleNamespace(candidates=None)))


class AntigravityCLITests(unittest.TestCase):
    def _agy_success(self, response_text: str, input_tokens: int = 12, output_tokens: int = 5):
        payload = {
            "conversation_id": "conv-1",
            "status": "SUCCESS",
            "response": response_text,
            "duration_seconds": 1.2,
            "num_turns": 1,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "thinking_tokens": 0,
                "total_tokens": input_tokens + output_tokens,
            },
        }
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    def test_defaults_to_antigravity_and_gemini_4_neon_medium(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(llm, "_resolve_agy_binary", return_value="/mock/bin/agy"):
                with contextlib.redirect_stderr(io.StringIO()):
                    client = llm.LLMClient()
        self.assertEqual(client.provider, "antigravity")
        self.assertEqual(client.model, "gemini-4-neon-medium")
        self.assertEqual(
            client._antigravity_fallback_models,
            ("gemini-4-carbon-medium", "gemini-4-hydrogen-medium"),
        )

    def test_upgrades_legacy_gemini_models_and_preserves_gemini_4_variants(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(llm, "_resolve_agy_binary", return_value="/mock/bin/agy"):
                with contextlib.redirect_stderr(io.StringIO()):
                    c_old_1 = llm.LLMClient(model="gemini-3.7-flash")
                    c_old_2 = llm.LLMClient(model="gemini-3.8-flash-tiered")
                    c_v4 = llm.LLMClient(model="gemini-4-carbon-high")
        self.assertEqual(c_old_1.model, "gemini-4-neon-medium")
        self.assertEqual(c_old_2.model, "gemini-4-neon-medium")
        self.assertEqual(c_v4.model, "gemini-4-carbon-high")

    def test_complete_parses_json_envelope_usage_and_strips_fences(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["input"] = kwargs.get("input")
            return self._agy_success('```json\n{"ok": true}\n```', input_tokens=40, output_tokens=9)

        with patch.dict(os.environ, {}, clear=True):
            with patch.object(llm, "_resolve_agy_binary", return_value="/mock/bin/agy"):
                with contextlib.redirect_stderr(io.StringIO()):
                    client = llm.LLMClient()
                with patch.object(llm.subprocess, "run", side_effect=fake_run):
                    out = client.complete(
                        "Be concise",
                        [{"role": "user", "content": "Say ok"}],
                        json_mode=True,
                    )
        self.assertEqual(out, '{"ok": true}')
        self.assertEqual(client.input_tokens, 40)
        self.assertEqual(client.output_tokens, 9)
        self.assertEqual(client.total_tokens, 49)
        self.assertIn("gemini-4-neon-medium", captured["cmd"])

    def test_rotates_to_fallback_model_on_transient_failure(self):
        seen_models = []

        def fake_run(cmd, **kwargs):
            model = cmd[cmd.index("--model") + 1]
            seen_models.append(model)
            if model == "gemini-4-neon-medium":
                return types.SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({"status": "ERROR", "error": "rate limit 429"}),
                    stderr="",
                )
            return self._agy_success("fallback ok")

        with patch.dict(os.environ, {}, clear=True):
            with patch.object(llm, "_resolve_agy_binary", return_value="/mock/bin/agy"):
                with contextlib.redirect_stderr(io.StringIO()):
                    client = llm.LLMClient()
                with patch.object(llm, "ANTIGRAVITY_MAX_RETRIES", 1), \
                        patch.object(llm.time, "sleep"), \
                        contextlib.redirect_stderr(io.StringIO()):
                    with patch.object(llm.subprocess, "run", side_effect=fake_run):
                        out = client.complete("sys", [{"role": "user", "content": "hi"}])
        self.assertEqual(out, "fallback ok")
        self.assertEqual(seen_models, ["gemini-4-neon-medium", "gemini-4-carbon-medium"])

    def test_image_attachment_writes_file_and_enables_view_file_permission(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            cwd = Path(kwargs["cwd"])
            captured["files"] = [p.name for p in cwd.iterdir()]
            captured["settings"] = json.loads(cmd[cmd.index("--settings") + 1])
            captured["input"] = kwargs["input"]
            return self._agy_success("COVER")

        with patch.dict(os.environ, {}, clear=True):
            with patch.object(llm, "_resolve_agy_binary", return_value="/mock/bin/agy"):
                with contextlib.redirect_stderr(io.StringIO()):
                    client = llm.LLMClient()
                with patch.object(llm.subprocess, "run", side_effect=fake_run):
                    out = client.complete(
                        "Classify",
                        [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "image",
                                        "source": {"media_type": "image/png", "data": "AQI="},
                                    },
                                    {"type": "text", "text": "Is this a cover?"},
                                ],
                            }
                        ],
                    )
        self.assertEqual(out, "COVER")
        self.assertEqual(captured["files"], ["attachment_1.png"])
        self.assertEqual(captured["settings"]["toolPermission"], "request-review")
        self.assertIn("attachment_1.png", captured["input"])


if __name__ == "__main__":
    unittest.main()
