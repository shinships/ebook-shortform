import contextlib
import importlib.util
import io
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


if __name__ == "__main__":
    unittest.main()
