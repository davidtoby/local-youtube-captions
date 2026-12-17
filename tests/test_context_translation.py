import http.client
import io
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from context_translation import request_api


class TranslationAPITest(unittest.TestCase):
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
