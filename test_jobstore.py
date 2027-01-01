"""Queue invariants with an adjustable clock and independent SQLite connections."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from jobstore import Store


class QueueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        clock = patch("jobstore.time")
        self.addCleanup(clock.stop)
        self.time = clock.start()
        self.now = 1800000000
        self.time.time.side_effect = lambda: self.now
        self.store = Store(self.directory)

    def test_validate(self):
        for brief in ("", "  ", "x" * 6001, None, "A\0B"):
            with self.assertRaises(ValueError):
                self.store.submit(brief)
        for kwargs in ({"attempts": True}, {"attempts": 0}, {"attempts": 101},
                       {"delay": -1}, {"delay": float("inf")}, {"every": float("nan")},
                       {"queue": "../out"}, {"key": ""}, {"kind": "bad\nkind"}, {"kind": "k"*81}):
            with self.assertRaises(ValueError):
                self.store.submit("project", **kwargs)
        with self.assertRaises(ValueError):
            self.store.claim("a", "worker", 0)
        with self.assertRaises(ValueError):
            self.store.get("unknown")
        self.assertEqual(self.store.list(), [])

    def test_idempotent_submission_and_scope(self):
        args = dict(brief="first", key="item-1", attempts=5, delay=1, every=30)
        initial = self.store.submit(**args)
        self.now += 3
        self.assertEqual(Store(self.directory).submit(**args), initial)
        self.assertNotEqual(self.store.submit(**args, queue="code")["id"], initial["id"])
        for field, value in (("brief", "other"), ("attempts", 6), ("delay", 0),
                             ("every", 20), ("kind", "design")):
            with self.assertRaises(ValueError):
                self.store.submit(**{**args, field: value})
        self.assertEqual(len(self.store.list()), 2)
        self.assertEqual(len(self.store.list(queue="code")), 1)

    def test_contested_claim_and_key(self):
        workers = 8
        barrier = Barrier(workers)

        def compete(i):
            store = Store(self.directory)
            barrier.wait(timeout=10)
            job = store.submit("build", key="one")
            barrier.wait(timeout=10)
            return job["id"], store.claim("default", f"worker-{i}")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(compete, range(workers)))
        self.assertEqual(len({job_id for job_id, _ in outcomes}), 1)
        self.assertEqual(sum(bool(claim) for _, claim in outcomes), 1)
        self.assertEqual(self.store.stats("default")["counts"]["running"], 1)

    def test_delay_order_and_durability(self):
        later = self.store.submit("delayed", delay=2)
        first = self.store.submit("a")
        second = self.store.submit("b")
        store = Store(self.directory)
        self.assertEqual(store.claim("default", "A")["id"], first["id"])
        self.assertEqual(store.claim("default", "B")["id"], second["id"])
        self.assertIsNone(self.store.claim("default", "C"))
        self.now += 2
        self.assertEqual(store.claim("default", "C")["id"], later["id"])
        self.assertEqual([j["id"] for j in store.list(limit=2)], [second["id"], first["id"]])

    def test_heartbeat_and_result_visibility(self):
        job = self.store.submit("brief", key="a")
        job_id = job["id"]
        token = self.store.claim("default", "worker")["token"]
        self.assertFalse(self.store.heartbeat(job_id, "stale"))
        self.assertFalse(self.store.finish(job_id, "stale", "done"))
        self.now += 45
        self.assertTrue(self.store.heartbeat(job_id, token, progress="Review"))
        self.now += 45
        self.assertTrue(self.store.heartbeat(job_id, token))
        self.assertIsNone(self.store.claim("default", "B"))
        self.assertEqual(self.store.get(job_id)["progress"], "Review")
        for record in (self.store.submit("brief", key="a"), self.store.get(job_id), self.store.list()[0]):
            self.assertNotIn("token", record)
            self.assertNotIn(token, repr(record))
        self.assertNotIn("brief", self.store.list()[0])
        self.assertTrue(self.store.finish(job_id, token, "done", artifact="one.zip", feedback="OK"))
        self.assertFalse(self.store.finish(job_id, token, "failed"))
        final = Store(self.directory).get(job_id)
        self.assertEqual((final["state"], final["artifact"], final["feedback"]), ("done", "one.zip", "OK"))
        self.assertIsNone(final["lease_until"])

    def test_crash_recovery_fences_old_worker_and_stops_at_limit(self):
        job_id = self.store.submit("build", attempts=2)["id"]
        first = self.store.claim("default", "worker", 10)
        self.now += 10
        self.assertFalse(self.store.heartbeat(job_id, first["token"]))
        second = Store(self.directory).claim("default", "worker", 5)
        self.assertEqual((second["id"], second["attempt"]), (job_id, 2))
        self.assertNotEqual(second["token"], first["token"])
        self.assertFalse(self.store.finish(job_id, first["token"], "done"))
        self.now += 5
        self.assertFalse(self.store.finish(job_id, second["token"], "done"))
        self.assertIsNone(self.store.claim("default", "worker"))
        self.assertEqual(self.store.get(job_id)["state"], "failed")

    def test_backoff_exhaustion_and_manual_retry(self):
        job_id = self.store.submit("unstable", attempts=9, every=1000)["id"]
        for n, wait in enumerate([5, 10, 20, 40, 80, 160, 300, 300, None], start=1):
            attempt = self.store.claim("default", "A")
            self.assertEqual(attempt["attempt"], n)
            self.assertTrue(self.store.finish(job_id, attempt["token"], "failed", error="timeout"))
            self.assertIsNone(self.store.claim("default", "A"))
            if wait:
                self.assertEqual(self.store.get(job_id)["available_at"], self.now + wait)
                self.now += wait
        self.now += 2000
        self.assertIsNone(self.store.claim("default", "A"))
        self.assertEqual(self.store.get(job_id)["error"], "timeout")
        child = self.store.retry(job_id)
        self.assertEqual((child["retry_of"], child["every"], child["attempt"]), (job_id, 0, 0))
        self.assertEqual(self.store.retry(job_id)["id"], child["id"])
        with self.assertRaises(ValueError):
            self.store.retry(child["id"])

    def test_recurring_jobs_run_after_completion_and_cancel_as_series(self):
        first = self.store.submit("reports", every=10, key="cycle")
        claim = self.store.claim("default", "A")
        self.now += 20
        self.assertIsNone(self.store.claim("default", "B"))
        self.assertTrue(self.store.finish(first["id"], claim["token"], "done"))
        self.assertEqual(self.store.submit("reports", every=10, key="cycle")["id"], first["id"])
        self.assertIsNone(self.store.claim("default", "B"))
        self.now += 10
        other = self.store.claim("default", "B")
        self.assertEqual(other["series"], first["id"])
        self.assertNotEqual(other["id"], first["id"])
        self.assertEqual(self.store.cancel(first["id"])["state"], "cancelled")
        self.assertFalse(self.store.heartbeat(other["id"], other["token"]))
        self.assertFalse(self.store.finish(other["id"], other["token"], "done"))
        self.assertEqual(self.store.get(first["id"])["state"], "done")
        self.now += 300
        self.assertIsNone(self.store.claim("default", "A"))
        self.assertEqual(len(self.store.list()), 2)

    def test_review_and_pending_cancellation_stop_recurrence(self):
        self.store.submit("review me", every=10)
        pending = self.store.submit("cancel me", every=10)
        self.assertEqual(self.store.cancel(pending["id"])["state"], "cancelled")
        claim = self.store.claim("default", "A")
        self.assertTrue(self.store.finish(claim["id"], claim["token"], "review", feedback="check"))
        self.now += 300
        self.assertIsNone(self.store.claim("default", "A"))
        self.assertEqual(self.store.get(claim["id"])["state"], "review")

    def test_pause_survives_restart_without_interrupting_work(self):
        self.store.submit("one")
        self.store.submit("two")
        self.store.submit("three", queue="different")
        job = self.store.claim("default", "A")
        self.assertTrue(self.store.pause("default")["paused"])
        store = Store(self.directory)
        self.assertTrue(store.finish(job["id"], job["token"], "done"))
        self.assertIsNone(store.claim("default", "B"))
        self.assertTrue(store.claim("different", "B"))
        self.assertEqual(store.stats("default")["counts"]["queued"], 1)
        self.assertFalse(store.resume("default")["paused"])
        self.assertTrue(self.store.claim("default", "B"))
