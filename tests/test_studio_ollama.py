import ssl
import subprocess
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from context_translation import request_api
from studio import Studio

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
