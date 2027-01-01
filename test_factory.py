"""Integration checks with the compiled engine and no external network calls."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock
from zipfile import ZipFile

import demo
from factory import Factory, accept_file, archive, save
from provider import ProviderError


PLAN = {"title": "Field notes", "files": [
    {"path": "notes/sample.md", "purpose": "A bird observation"},
    {"path": "README.md", "purpose": "Link to the observation"},
]}
REVISE = {"verdict": "revise", "feedback": "Add the missing link.", "paths": ["README.md"]}
PASSED = {"verdict": "pass", "feedback": "Link present.", "paths": []}


class ProjectTests(unittest.TestCase):
    def test_endpoint_to_zip(self):
        # Exercise the actual CLI and transport against a scripted loopback endpoint.
        expected = iter([PLAN, {"content": "Robin"}, {"content": "Read notes"}, REVISE,
                         {"content": "[Robin](notes/sample.md)"}, PASSED])
        calls = []

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, req["messages"][0]["content"],
                              json.loads(req["messages"][1]["content"])))
                data = json.dumps({"choices": [{"message": {
                    "content": json.dumps(next(expected))}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with HTTPServer(("127.0.0.1", 0), Endpoint) as server, tempfile.TemporaryDirectory() as work:
            runner = threading.Thread(target=server.serve_forever, daemon=True)
            runner.start()
            env = dict(os.environ, BLOODY_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                       BLOODY_MODEL="fake", BLOODY_API_KEY="")
            script = Path(__file__).resolve().with_name("factory.py")
            try:
                result = subprocess.run([sys.executable, "-B", script, "create", "Note a bird",
                                         "--yes", "--kind", "document"], env=env, cwd=work,
                                        text=True, capture_output=True, timeout=15)
            finally:
                server.shutdown()
                runner.join()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(calls), 6)
            self.assertTrue(all(path == "/v1/chat/completions" for path, _, _ in calls))
            self.assertIn("reader", calls[0][1])
            self.assertEqual(calls[2][2]["files"], {"notes/sample.md": "Robin"})
            self.assertEqual(calls[4][2]["feedback"], REVISE["feedback"])
            self.assertEqual(calls[4][2]["target"], "README.md")
            self.assertIn("[Robin]", calls[5][2]["files"]["README.md"])
            with ZipFile(Path(work) / "bloody-factory.zip") as bundle:
                self.assertEqual(bundle.namelist(), ["notes/sample.md", "README.md"])
                self.assertEqual(bundle.read("README.md"), b"[Robin](notes/sample.md)")

    def test_offline_never_calls_model(self):
        client = Mock()
        factory = Factory(client)
        plan = factory.plan(demo.BRIEF, "website", True)
        files, review = factory.build(demo.BRIEF, "website", True, plan, Mock())
        client.ask.assert_not_called()
        self.assertEqual(files, demo.FILES)
        self.assertIn("Offline", review["feedback"])
        self.assertEqual(archive(files), archive(files))
        with ZipFile(io.BytesIO(archive(files))) as z:
            self.assertEqual({name: z.read(name).decode() for name in z.namelist()}, demo.FILES)

    def test_review_cannot_add_a_target(self):
        client = Mock()
        client.ask.side_effect = [{"content": "A"}, {"content": "B"}, dict(REVISE, paths=["other"])]
        with self.assertRaises(ValueError):
            Factory(client).build("Brief", "auto", False, PLAN, Mock())
        self.assertEqual(client.ask.call_count, 3)

    def test_unresolved_review_stops_after_one_pass(self):
        client = Mock()
        client.ask.side_effect = [{"content": "A"}, {"content": "B"}, REVISE, {"content": "C"}, REVISE]
        files, review = Factory(client).build("Brief", "app", False, PLAN, Mock())
        self.assertEqual(review, REVISE)
        self.assertEqual(files, {"notes/sample.md": "A", "README.md": "C"})
        self.assertEqual(client.ask.call_count, 5)

    def test_invalid_input_and_provider_errors(self):
        client = Mock()
        client.ask.side_effect = ProviderError("Bad response")
        for text in ("", " ", "a" * 6001):
            with self.assertRaises(ValueError):
                Factory(client).plan(text, "auto", False)
        client.ask.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Bad response"):
            Factory(client).plan("Make a table", "data", False)
        with self.assertRaisesRegex(ValueError, "BLOODY_MODEL"):
            Factory().plan("Make a table", "data", False)

    def test_reject_invalid_outputs(self):
        for obj in ({}, {"content": 1}, {"content": ""}, {"content": "a\0b"},
                    {"content": "ok", "path": "extra"}, {"content": "a" * 131073}):
            with self.assertRaises(ValueError):
                accept_file(obj, "text", {})
        with self.assertRaises(ValueError):
            accept_file({"content": "z"}, "z", {"a": "x" * 524288})
        for path in ("../../notes", "/etc/test", "C:/file", ".env", "app/CON"):
            with self.assertRaises(ValueError):
                archive({path: "bad"})

    def test_export_never_overwrites(self):
        with tempfile.TemporaryDirectory() as work:
            name = Path(work) / "old.zip"
            name.write_bytes(b"old")
            with self.assertRaises(ValueError):
                save(name, b"new")
            self.assertEqual(name.read_bytes(), b"old")


if __name__ == "__main__":
    unittest.main()
