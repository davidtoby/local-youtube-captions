import io
import json
import ssl
import subprocess
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch
from urllib.error import URLError

from context_translation import OLLAMA_MAX_TOKENS, polish_and_translate, request_api
from studio import Studio, StudioError

PROVIDER = {
    "api_type": "ollama_chat", "endpoint": "https://studio-host.example:11443/api/chat",
    "host": "studio-host.example", "model": "test-model", "key": "", "label": "Studio test",
}


class StudioOllamaTest(unittest.TestCase):
    def opener(self):
        opener = Mock()
        opener.open.side_effect = URLError(ssl.SSLCertVerificationError(1, "untrusted issuer"))
        return opener

    def test_matching_studio_endpoint_uses_authenticated_ssh_route(self):
        studio = Mock(destination="reader@studio-host.example")
        studio.ollama_chat.return_value = {"message": {"content": "Example response."}}
        with (
            patch("studio.Studio.configured", return_value=studio),
            patch("context_translation.urllib.request.build_opener", return_value=self.opener()) as direct,
        ):
            self.assertEqual(request_api(PROVIDER, "Example prompt."), "Example response.")
        direct.assert_not_called()
        request = studio.ollama_chat.call_args.args[0]
        self.assertEqual(request["model"], "test-model")
        self.assertEqual(request["options"]["num_predict"], OLLAMA_MAX_TOKENS)
        self.assertFalse(request["stream"])

    def test_different_https_host_keeps_certificate_validation(self):
        studio = Mock(destination="reader@other-host.example")
        with (
            patch("studio.Studio.configured", return_value=studio),
            patch("context_translation.urllib.request.build_opener", return_value=self.opener()),
            self.assertRaisesRegex(RuntimeError, "证书校验失败"),
        ):
            request_api(PROVIDER, "Example prompt.")
        studio.ollama_chat.assert_not_called()

    def test_provider_with_its_own_key_keeps_configured_https_transport(self):
        studio = Mock(destination="reader@studio-host.example")
        opener = self.opener()
        with (
            patch("studio.Studio.configured", return_value=studio),
            patch("context_translation.urllib.request.build_opener", return_value=opener),
            self.assertRaisesRegex(RuntimeError, "证书校验失败"),
        ):
            request_api(PROVIDER | {"key": "example-key"}, "Example prompt.")
        studio.ollama_chat.assert_not_called()
        self.assertEqual(opener.open.call_args.args[0].get_header("Authorization"), "Bearer example-key")

    def test_ollama_transport_sends_prompt_on_stdin_to_remote_loopback(self):
        studio = Studio("reader@studio-host.example", "Studio test", None)
        result = subprocess.CompletedProcess([], 0, '{"message":{"content":"OK"}}\n200', "")
        with patch("studio.subprocess.run", return_value=result) as run:
            self.assertEqual(studio.ollama_chat({"prompt": "Sample prompt"})["message"]["content"], "OK")
        command = run.call_args.args[0]
        self.assertIn("-oStrictHostKeyChecking=yes", command)
        self.assertIn("-oForwardAgent=no", command)
        self.assertIn("http://127.0.0.1:11434/api/chat", command[-1])
        self.assertNotIn("Sample prompt", command[-1])
        self.assertIn("Sample prompt", run.call_args.kwargs["input"])

    def test_output_limit_splits_batch_and_preserves_cue_order(self):
        studio = Mock(destination="reader@studio-host.example")
        studio.ollama_chat.side_effect = [
            {"done_reason": "length", "message": {"content": '{"1": "partial'}},
            {"done_reason": "stop", "message": {"content": '{"1": "第一条"}'}},
            {"done_reason": "stop", "message": {"content": '{"2": "第二条"}'}},
        ]
        log = io.StringIO()
        with patch("studio.Studio.configured", return_value=studio), redirect_stderr(log):
            pairs = polish_and_translate(["First", "Second"], "中文", provider=PROVIDER, correct_source=False)
        self.assertEqual(pairs, [("First", "第一条"), ("Second", "第二条")])
        for call, keys in zip(studio.ollama_chat.call_args_list, (["1", "2"], ["1"], ["2"]), strict=True):
            prompt = call.args[0]["messages"][0]["content"]
            self.assertEqual(list(json.loads(prompt.partition("\n")[2])["subtitles"]), keys)
        self.assertEqual(json.loads(log.getvalue()), {
            "event": "translation_output_limit", "first_cue": 1, "last_cue": 2,
            "max_tokens": OLLAMA_MAX_TOKENS, "split": True,
        })

    def test_single_cue_at_output_limit_fails_with_cue_number(self):
        studio = Mock(destination="reader@studio-host.example")
        studio.ollama_chat.return_value = {"done_reason": "length"}
        with (
            patch("studio.Studio.configured", return_value=studio),
            redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(ValueError, "第 1 条字幕达到输出上限"),
        ):
            polish_and_translate(["Example"], "中文", provider=PROVIDER)
        studio.ollama_chat.assert_called_once()

    def test_transport_distinguishes_curl_timeout_and_ssh_failure(self):
        studio = Studio("reader@studio-host.example", "Studio test", None)
        for code, message in ((7, "无法连接 .*Ollama"), (28, "Ollama请求超过 180 秒"), (255, "SSH 会话")):
            with (
                self.subTest(code=code),
                patch("studio.subprocess.run", return_value=subprocess.CompletedProcess([], code, "", "private details")),
                self.assertRaisesRegex(StudioError, message) as error,
            ):
                studio.ollama_chat({})
            self.assertNotIn("private details", str(error.exception))
