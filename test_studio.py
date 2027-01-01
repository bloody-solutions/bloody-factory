import http.client
import json
import time
import unittest
from threading import Event, Thread
from unittest.mock import patch

from studio import MAX_BODY, MAX_JOBS, Studio


BRIEF = {"brief": "Make a guide", "kind": "guide", "demo": True}
PLAN = {"title": "Guide", "files": [{"path": "guide.txt", "purpose": "Explain it"}]}
FILES = {"guide.txt": "Welcome"}
REVIEW = {"verdict": "pass", "feedback": "Ready", "paths": []}


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.release = Event()
        self.started = Event()

        def plan(brief, kind, demo):
            if brief == "bad":
                raise ValueError("Check your brief.")
            if brief == "fail":
                raise RuntimeError("private details")
            return PLAN

        def build(brief, kind, demo, plan, progress):
            if brief == "broken":
                raise RuntimeError("private details")
            progress("Writing", 1, 2)
            self.started.set()
            self.release.wait(timeout=3)
            return FILES, REVIEW

        self.server = Studio(0, "test-model", None, plan, build, lambda files: files["guide.txt"].encode())
        Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.release.set)
        self.headers = {"Origin": self.server.origin, "Content-Type": "application/json",
                        "X-Factory-Token": self.server.config["token"]}

    def request(self, path, body=None, headers=None, status=200):
        method = "POST" if body is not None else "GET"
        if headers is None:
            headers = self.headers if body is not None else {}
        data = json.dumps(body) if body is not None else None
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request(method, path, data, headers)
            reply = conn.getresponse()
            raw = reply.read()
            self.assertEqual(reply.status, status, raw)
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            self.assertIn("frame-ancestors 'none'", reply.getheader("Content-Security-Policy"))
            if reply.headers.get_content_type() == "application/json":
                obj = json.loads(raw)
                if status >= 400:
                    self.assertIn("error", obj)
                return obj
            return raw
        finally:
            conn.close()

    def finished(self, path):
        until = time.monotonic() + 2
        while time.monotonic() < until:
            state = self.request(path)
            if state["status"] != "building":
                return state
            time.sleep(0.01)
        self.fail("Build did not finish")

    def test_round_trip(self):
        with patch("studio.Path.read_bytes", return_value=b"<html>"):
            self.assertEqual(self.request("/"), b"<html>")
        self.assertEqual(self.request("/api/config"), self.server.config)
        result = self.request("/api/plan", BRIEF)
        self.assertEqual(result["plan"], PLAN)
        item = {"id": result["id"]}
        path = "/api/jobs/" + result["id"]
        self.request(path, status=409)
        self.assertEqual(self.request("/api/build", item, status=202), {"ok": True})
        self.assertTrue(self.started.wait(timeout=1))
        self.assertEqual(self.request(path), {"progress": "Writing", "status": "building",
                                              "completed": 1, "total": 2})
        self.request(path + "/download.zip", status=409)
        self.request("/api/build", item, status=409)
        self.release.set()
        state = self.finished(path)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["files"], FILES)
        self.assertEqual(state["review"], REVIEW)
        self.assertEqual(self.request(path + "/download.zip"), b"Welcome")

    def test_origin_and_token(self):
        self.request("/api/config", headers={"Host": "example.org"}, status=403)
        self.request("/api/config", headers={"Sec-Fetch-Site": "cross-site"}, status=403)
        for headers in ({"Origin": "https://example.org"}, {"Origin": "null"},
                        {"Host": "example.org"}, {"X-Factory-Token": "wrong"}):
            self.request("/api/plan", BRIEF, self.headers | headers, 403)
        for missing in ("Origin", "X-Factory-Token"):
            self.request("/api/plan", BRIEF, {k: v for k, v in self.headers.items() if k != missing}, 403)

    def test_limits_and_errors(self):
        self.request("/api/plan", {}, status=400)
        self.request("/api/plan", BRIEF | {"demo": "false"}, status=400)
        self.request("/api/plan", BRIEF | {"brief": "a" * MAX_BODY}, status=413)
        self.request("/api/plan", BRIEF, self.headers | {"Content-Type": "text/plain"}, 415)
        self.request("/api/build", {"id": "missing"}, status=404)
        self.request("/../provider.py", status=404)
        err = self.request("/api/plan", BRIEF | {"brief": "bad"}, status=400)
        self.assertEqual(err["error"], "Check your brief.")
        err = self.request("/api/plan", BRIEF | {"brief": "fail"}, status=500)
        self.assertNotIn("private", err["error"])
        key = self.request("/api/plan", BRIEF | {"brief": "broken"})["id"]
        self.request("/api/build", {"id": key}, status=202)
        state = self.finished("/api/jobs/" + key)
        self.assertEqual(state["status"], "error")
        self.assertNotIn("private", state["error"])

    def test_queue_and_history_limits(self):
        keys = [self.request("/api/plan", BRIEF)["id"] for _ in range(MAX_JOBS + 1)]
        self.request("/api/build", {"id": keys[0]}, status=404)
        for key in keys[1:3]:
            self.request("/api/build", {"id": key}, status=202)
        self.request("/api/build", {"id": keys[3]}, status=429)
        self.request("/api/plan", BRIEF, status=429)


if __name__ == "__main__":
    unittest.main()
