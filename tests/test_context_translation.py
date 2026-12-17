import http.client
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from context_translation import API_MAX_TOKENS, TranslationTruncated, request_api
from model_config import providers


class TranslationAPITest(unittest.TestCase):
    def test_provider_config_reads_each_protocols_endpoint(self):
        protocols = {
            "openai_chat_completions": "chat_completions_url",
            "openai_responses": "responses_url",
            "anthropic_messages": "messages_url",
            "ollama_chat": "chat_url",
        }
        definitions = [
            f'[providers.{api}]\napi_type = "{api}"\n{field} = "https://example.com/{field}"\n'
            f'model = "fixture"\napi_key = "{"" if api == "ollama_chat" else "fixture-key"}"\n'
            for api, field in protocols.items()
        ]
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "providers.toml"
            file.write_text("\n".join(definitions), encoding="utf-8")
            actual = providers(file)
        self.assertEqual({key: entry["endpoint"] for key, entry in actual.items()},
                         {f"api:{api}": f"https://example.com/{field}" for api, field in protocols.items()})

    def test_protocols_send_native_payloads_and_only_read_final_text(self):
        cases = (
            ("anthropic_messages", "x-api-key", "fixture-key",
             {"model": "fixture", "messages": [{"role": "user", "content": "Prompt"}],
              "max_tokens": API_MAX_TOKENS, "temperature": 0},
             {"content": [{"type": "thinking", "thinking": "private reasoning"},
                          {"type": "text", "text": "Final"}, {"type": "text", "text": " text"}]}),
            ("openai_responses", "authorization", "Bearer fixture-key",
             {"model": "fixture", "input": "Prompt", "max_output_tokens": API_MAX_TOKENS,
              "reasoning": {"effort": "low"}, "store": False},
             {"status": "completed", "output": [{"type": "reasoning", "summary": []},
               {"type": "message", "content": [{"type": "output_text", "text": "Final text"}]}]}),
            ("openai_chat_completions", "authorization", "Bearer fixture-key",
             {"model": "fixture", "messages": [{"role": "user", "content": "Prompt"}],
              "max_tokens": API_MAX_TOKENS, "temperature": 0},
             {"choices": [{"message": {"reasoning_content": "private reasoning", "content": "Final text"}}]}),
        )
        for api, header, auth, expected, result in cases:
            with self.subTest(api=api):
                provider = {"api_type": api, "model": "fixture", "label": "Fixture", "key": "fixture-key",
                            "host": "example.com", "endpoint": "https://example.com/" + api}
                opener = Mock()
                opener.open.return_value = io.StringIO(json.dumps(result))
                with patch("context_translation.urllib.request.build_opener", return_value=opener):
                    self.assertEqual(request_api(provider, "Prompt"), "Final text")
                request = opener.open.call_args.args[0]
                headers = {k.lower(): v for k, v in request.header_items()}
                self.assertEqual(headers[header], auth)
                if api == "anthropic_messages":
                    self.assertEqual(headers["anthropic-version"], "2023-06-01")
                if header != "authorization":
                    self.assertNotIn("authorization", headers)
                self.assertEqual(json.loads(request.data), expected)

    def test_provider_reports_output_limit_before_reading_partial_text(self):
        cases = {
            "anthropic_messages": {"stop_reason": "max_tokens"},
            "openai_responses": {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
        }
        for api, result in cases.items():
            with self.subTest(api=api):
                provider = {"api_type": api, "model": "fixture", "label": "Fixture", "key": "fixture-key",
                            "host": "example.com", "endpoint": "https://example.com/" + api}
                opener = Mock()
                opener.open.return_value = io.StringIO(json.dumps(result))
                with (
                    patch("context_translation.urllib.request.build_opener", return_value=opener),
                    self.assertRaises(TranslationTruncated) as error,
                ):
                    request_api(provider, "Prompt")
                self.assertEqual(error.exception.max_tokens, API_MAX_TOKENS)

    def test_network_and_response_failures_report_distinct_causes(self):
        provider = {
            "api_type": "openai_chat_completions", "endpoint": "https://example.com/chat/completions",
            "host": "example.com", "model": "example", "key": "", "label": "Example API",
        }
        cases = (
            (URLError(TimeoutError("private details")), "请求超时"),
            (TimeoutError("private details"), "请求超时"),
            (http.client.RemoteDisconnected("private details"), "连接中断"),
            (io.StringIO('{"choices": []}'), "返回格式异常"),
        )
        for result, message in cases:
            with self.subTest(message=message):
                opener = Mock()
                if isinstance(result, Exception):
                    opener.open.side_effect = result
                else:
                    opener.open.return_value = result
                with (
                    patch("context_translation.urllib.request.build_opener", return_value=opener),
                    self.assertRaisesRegex(RuntimeError, f"Example API.*{message}") as error,
                ):
                    request_api(provider, "Test prompt")
                self.assertNotIn("private details", str(error.exception))
