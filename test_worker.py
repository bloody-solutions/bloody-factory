"""Exercise the real CLI and worker with private queues and no model calls."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import unittest
from zipfile import ZipFile

import demo


ROOT = Path(__file__).resolve().parent
CLI = [sys.executable, "-B", "factory.py"]
QUEUE = ["--queue", "build"]
AGENT = """
import fcntl, os, sys, time
from pathlib import Path

prompt = sys.stdin.read()
Path("result.txt").write_text(os.environ["BLOODY_JOB_ID"] + chr(10) + prompt, encoding="utf-8")
if "failed example" in prompt:
    sys.exit(2)
if "slow example" in prompt:
    with open(sys.argv[1], "w") as marker:
        fcntl.flock(marker, fcntl.LOCK_EX)
        marker.write("started")
        marker.flush()
        # Exit even if a failed assertion tears down the fixture early.
        until = time.monotonic() + 30
        while time.monotonic() < until and Path(marker.name).exists():
            time.sleep(0.1)
"""


@unittest.skipUnless(os.name == "posix", "The worker manages POSIX process groups")
class WorkerTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.root), TMPDIR=str(self.root),
                        BLOODY_HOME=str(self.root / "factory"), PYTHONUTF8="1")
        self.output = self.root / "result.zip"
        self.marker = self.root / "agent.lock"

    def cli(self, *args, fail=False):
        result = subprocess.run([*CLI, *args], cwd=ROOT, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode == 0, not fail, (args, result.stderr, result.stdout))
        if not fail and args[0] in ("submit", "show", "jobs"):
            return json.loads(result.stdout)

    def start(self, timeout=10):
        script = self.root / "fake agent.py"
        script.write_text(AGENT, encoding="utf-8")
        cmd = [*CLI, "worker", *QUEUE, "--poll", "0.1", "--timeout", str(timeout),
               "--agent", sys.executable, "-B", script, self.marker]
        process = subprocess.Popen(cmd, cwd=ROOT, env=self.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL)

        def stop():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                    self.fail("Worker ignored SIGTERM")

        self.addCleanup(stop)
        self.addCleanup(self.marker.unlink, missing_ok=True)
        return process

    def submit(self, brief):
        return self.cli("submit", brief, *QUEUE, "--attempts", "1")["id"]

    def wait_for(self, job, state):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            row = self.cli("show", job)
            if row["state"] == state:
                return row
            if row["state"] not in ("queued", "running"):
                break
            time.sleep(0.1)
        self.fail(f"Expected {state}, got {row}")

    def test_queued_model_revision_and_review_hold(self):
        plan = {"title": "Notes", "files": [{"path": "notes.md", "purpose": "A bird list"}]}
        revise = {"verdict": "revise", "feedback": "Add the second bird.", "paths": ["notes.md"]}
        responses = iter([plan, {"content": "Robin"}, revise, {"content": "Robin and thrush"}, revise])
        calls = []

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append(json.loads(req["messages"][1]["content"]))
                payload = json.dumps({"choices": [{"message": {
                    "content": json.dumps(next(responses))}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
            self.env.update(BLOODY_MODEL="local", BLOODY_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                job = self.cli("submit", "List two birds", *QUEUE, "--every", "10")["id"]
                self.cli("worker", *QUEUE, "--once", fail=True)
            finally:
                server.shutdown()
                thread.join()
        row = self.cli("show", job)
        self.assertEqual(row["state"], "review")
        self.assertIn("Add the second bird", row["feedback"])
        self.assertEqual(len(self.cli("jobs")), 1)
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[-2]["target"], "notes.md")
        self.cli("export", job, "-o", self.output)
        with ZipFile(self.output) as z:
            self.assertEqual(z.read("notes.md"), b"Robin and thrush")

    def test_service_settings_and_shared_instructions_reload(self):
        guide = self.root / "shared.md"
        script = self.root / "agent.py"
        script.write_text(AGENT, encoding="utf-8")
        self.env.update(BLOODY_AGENT=json.dumps([sys.executable, "-B", str(script)]),
                        BLOODY_INSTRUCTIONS=str(guide))
        guide.write_text("Use UTC.", encoding="utf-8")
        process = subprocess.Popen([*CLI, "worker", *QUEUE, "--poll", "0.1"], cwd=ROOT,
                                   env=self.env, stdout=subprocess.DEVNULL)
        try:
            for index, rule in enumerate(("Use UTC.", "Use local time.")):
                guide.write_text(rule, encoding="utf-8")
                job = self.submit("Build a clock")
                self.wait_for(job, "done")
                path = self.root / f"{index}.zip"
                self.cli("export", job, "-o", path)
                with ZipFile(path) as z:
                    self.assertEqual(z.namelist(), ["result.txt"])
                    self.assertIn(rule, z.read("result.txt").decode())
        finally:
            process.terminate()
            process.wait(timeout=5)

    def test_once_respects_durable_pause_and_idempotency(self):
        once = ["worker", *QUEUE, "--once", "--demo"]
        self.cli("pause", *QUEUE)
        first = ["submit", demo.BRIEF, *QUEUE, "--key", "first"]
        job = self.cli(*first)["id"]
        self.assertEqual(job, self.cli(*first)["id"])
        self.cli(*once)
        self.assertEqual(self.cli("show", job)["state"], "queued")
        self.cli("resume", *QUEUE)
        other = self.cli("submit", demo.BRIEF, "--queue", "other")["id"]
        second = self.submit(demo.BRIEF)
        self.cli(*once)
        self.assertEqual(self.cli("show", job)["state"], "done")
        self.assertEqual(self.cli("show", second)["state"], "queued")
        self.assertEqual({j["id"] for j in self.cli("jobs", *QUEUE)}, {job, second})
        self.cli(*once)
        self.cli(*once)  # No eligible work. Exit without waiting.
        self.assertEqual(self.cli("show", second)["state"], "done")
        self.assertEqual(self.cli("show", other)["state"], "queued")
        self.cli("export", job, "-o", self.output)
        with ZipFile(self.output) as z:
            self.assertEqual({p: z.read(p).decode() for p in z.namelist()}, demo.FILES)

    def test_background_agent_keeps_working_after_failure(self):
        process = self.start()
        failed = self.submit("failed example")
        self.wait_for(failed, "failed")
        self.cli("export", failed, "-o", self.output, fail=True)
        self.assertFalse(self.output.exists())
        brief = 'Write "Tea & coffee" | 50% off, $5 for two.\nUse the label $HOME literally.'
        job = self.submit(brief)
        self.wait_for(job, "done")
        self.assertIsNone(process.poll())
        self.cli("export", job, "-o", self.output)
        with ZipFile(self.output) as z:
            text = z.read("result.txt").decode()
            self.assertTrue(text.startswith(job + "\n"))
            self.assertIn(brief, text)
        self.output.write_bytes(b"keep")
        self.cli("export", job, "-o", self.output, fail=True)
        self.assertEqual(self.output.read_bytes(), b"keep")

    def slow_job(self, timeout):
        process = self.start(timeout)
        job = self.submit("slow example")
        deadline = time.monotonic() + 8
        while not (self.marker.exists() and self.marker.stat().st_size):
            if time.monotonic() > deadline:
                self.fail(f"Agent didn't start. Job was {self.cli('show', job)}")
            time.sleep(0.05)
        return job, process

    def assert_agent_stopped(self):
        # A terminal database state alone doesn't prove the child was stopped.
        import fcntl
        deadline = time.monotonic() + 6
        with self.marker.open() as marker:
            while time.monotonic() < deadline:
                try:
                    fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    time.sleep(0.05)
        self.fail("Agent still holds the lock")

    def test_cancel_stops_running_agent(self):
        job, _ = self.slow_job(30)
        self.cli("cancel", job)
        self.assert_agent_stopped()
        self.assertEqual(self.cli("show", job)["state"], "cancelled")
        self.wait_for(self.submit("Next request"), "done")

    def test_timeout_stops_agent_and_releases_worker(self):
        job, _ = self.slow_job(2)
        self.wait_for(job, "failed")
        self.assert_agent_stopped()
        self.wait_for(self.submit("Next request"), "done")

    def test_watchdog_stops_agent_after_supervisor_crash(self):
        _, process = self.slow_job(30)
        process.kill()
        process.wait(timeout=3)
        self.assert_agent_stopped()
        self.assertFalse(list(self.root.rglob("*.zip")))


if __name__ == "__main__":
    unittest.main()
