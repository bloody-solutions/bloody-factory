import json
import unittest
from unittest.mock import patch

from provider import Client, MAX_RESPONSE, ProviderError


LOCAL = "http://127.0.0.1:11434/v1/"


def reply(text, reason="stop"):
    choice = {"message": {"content": text}, "finish_reason": reason}
    return json.dumps({"choices": [choice]}).encode()


class ClientTests(unittest.TestCase):
    def setUp(self):
        # Replace both connection factories. No test can contact a real provider.
        self.plain = self._patch("provider.http.HTTPConnection")
        self.tls = self._patch("provider.http.HTTPSConnection")
        self.conn = self.plain.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = reply('{"content":"done"}')
        self.client = Client(LOCAL, "local-model")

    def _patch(self, target):
        mock = patch(target, autospec=True)
        self.addCleanup(mock.stop)
        return mock.start()

    def test_local_request(self):
        context = {"brief": "Café", "revision": 2}
        self.assertEqual(self.client.ask("Write", context), {"content": "done"})
        self.plain.assert_called_once_with("127.0.0.1", 11434, timeout=120)
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/chat/completions"))
        self.assertNotIn("Authorization", kwargs["headers"])
        request = json.loads(kwargs["body"])
        self.assertEqual(request["model"], "local-model")
        self.assertFalse(request["stream"])
        self.assertEqual(request["messages"][0], {"role": "system", "content": "Write"})
        self.assertEqual(json.loads(request["messages"][1]["content"]), context)
        self.conn.close.assert_called_once()

    def test_hosted_request(self):
        self.tls.return_value.getresponse.return_value = self.response
        client = Client("https://example.test/api/v1", "model", "fake-token", 10)
        self.response.read.return_value = reply('```json\n{"ready":true}\n```')
        self.assertEqual(client.ask("Review", {}), {"ready": True})
        self.tls.assert_called_once_with("example.test", None, timeout=10)
        args, kwargs = self.tls.return_value.request.call_args
        self.assertEqual(args[1], "/api/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer fake-token")
        self.assertNotIn(b"fake-token", kwargs["body"])

    def test_settings(self):
        for bad in ("http://example.test", "http://localhost.example.test", "http://127.0.0.1@evil.test",
                    "https://key@example.test", "https://example.test/?key=x", "https://example.test/#bad",
                    "http://localhost:90000", "file:///tmp", "https://", "http://localhost\n"):
            with self.subTest(bad=bad), self.assertRaises(ProviderError):
                Client(bad, "local-model")
        Client("http://[::1]:11434/v1", "llm")
        Client("http://localhost", "llm")
        with self.assertRaises(ProviderError):
            Client(LOCAL, "llm", "injected\nheader")
        with self.assertRaises(ProviderError):
            Client(LOCAL, " ")

    def test_reject_bad_outputs(self):
        for data in (b"{}", b"not-json", b'{"choices": [], "choices": []}', reply("[]"),
                     reply('{"x":{"a":1,"a":2}}'), reply('{"a":NaN}'), reply('{"a":1e9999}'),
                     reply("extra {}"), reply('```json\n{}'), reply("{}", "length"), reply(None)):
            self.response.read.return_value = data
            with self.subTest(data=data), self.assertRaises(ProviderError):
                self.client.ask("Work", {})

    def test_limit_reply_size(self):
        self.response.read.return_value = b"x" * (MAX_RESPONSE + 1)
        with self.assertRaisesRegex(ProviderError, "4 MiB"):
            self.client.ask("Work", {})
        self.response.read.assert_called_once_with(MAX_RESPONSE + 1)

    def test_no_follow_or_error_body(self):
        for status in (301, 307, 401, 403, 404, 429, 500):
            self.response.status = status
            self.response.reason = "private"
            self.response.read.return_value = b"private"
            self.conn.request.reset_mock()
            with self.subTest(status=status), self.assertRaises(ProviderError) as error:
                self.client.ask("Work", {})
            self.assertNotIn("private", str(error.exception))
            self.conn.request.assert_called_once()
            self.response.read.assert_not_called()

    def test_network_error_is_redacted(self):
        for cause in (OSError("private"), TimeoutError("private")):
            self.conn.request.side_effect = cause
            with self.assertRaises(ProviderError) as error:
                self.client.ask("Work", {})
            self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.conn.close.call_count, 2)


if __name__ == "__main__":
    unittest.main()
