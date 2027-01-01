"""One local SQLite queue store, safe to open from independent worker processes.

Times are Unix seconds. A lease is valid only until lease_until. Work is at
least once, so a worker must keep each attempt's output separate until finish
returns True. Only a successful completion schedules another occurrence.
"""

from contextlib import closing, contextmanager
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid


STATES = ("queued", "running", "done", "review", "failed", "cancelled")
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, series TEXT NOT NULL, retry_of TEXT UNIQUE,
    queue TEXT NOT NULL, key TEXT, brief TEXT NOT NULL, kind TEXT NOT NULL,
    attempts INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
    delay REAL NOT NULL, every REAL NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
    created_at REAL NOT NULL, updated_at REAL NOT NULL, available_at REAL NOT NULL,
    worker TEXT, token TEXT, lease_until REAL, progress TEXT,
    artifact TEXT, feedback TEXT, error TEXT,
    UNIQUE (queue, key)
);
CREATE INDEX IF NOT EXISTS ready ON jobs(queue, available_at) WHERE state='queued';
CREATE INDEX IF NOT EXISTS expiry ON jobs(lease_until) WHERE state='running';
CREATE UNIQUE INDEX IF NOT EXISTS active ON jobs(series) WHERE state IN ('queued','running');
CREATE TABLE IF NOT EXISTS paused (queue TEXT PRIMARY KEY);
"""


def _check_queue(queue):
    if not isinstance(queue, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", queue):
        raise ValueError("Use a queue name of 1 to 64 letters, digits, underscores, dots or hyphens.")


def _label(name, value, limit=200):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > limit:
        raise ValueError(f"Use a non-empty {name} up to {limit} printable characters.")


def _check_lease(lease):
    if type(lease) not in (int, float) or not 0 < lease <= 86400:
        raise ValueError("The lease must be positive and at most one day.")


def _job(db, job_id, *, claimed=False):
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown job.")
    job = dict(row)
    if not claimed:
        del job["token"]
    return job


def _insert(db, now, brief, kind, queue, key, attempts, delay, every, *, series=None, retry_of=None):
    job_id = uuid.uuid4().hex
    db.execute("""INSERT INTO jobs
        (id, series, retry_of, brief, kind, queue, key, attempts, delay, every,
         created_at, updated_at, available_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (job_id, series or job_id, retry_of, brief, kind, queue, key, attempts, delay, every,
         now, now, now + delay))
    return _job(db, job_id)


def _stats(db, queue):
    paused = db.execute("SELECT 1 FROM paused WHERE queue=?", (queue,)).fetchone()
    counts = dict.fromkeys(STATES, 0)
    counts.update(db.execute("SELECT state, COUNT(*) FROM jobs WHERE queue=? GROUP BY state", (queue,)))
    return {"queue": queue, "paused": bool(paused), "counts": counts}


class Store:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / "jobs.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _transaction(self):
        # Decide ownership only after acquiring the write lock. Even a status
        # query should show a dead worker's job as eligible or exhausted.
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("""UPDATE jobs SET
                state=CASE WHEN attempt>=attempts THEN 'failed' ELSE 'queued' END,
                updated_at=?, available_at=?, lease_until=NULL, token=NULL,
                progress=NULL, error='Worker lease expired'
                WHERE state='running' AND lease_until<=?""", (now, now, now))
            yield db, now

    def submit(self, brief, kind="auto", queue="default", *, key=None, attempts=3, delay=0, every=0):
        """A reused key returns the original job only for the same request."""
        _check_queue(queue)
        _label("project kind", kind, 80)
        if not isinstance(brief, str) or not brief.strip() or len(brief) > 6000 or "\0" in brief:
            raise ValueError("Write a brief of 1 to 6000 characters without null bytes.")
        if key is not None:
            _label("key", key)
        if type(attempts) is not int or not 1 <= attempts <= 100:
            raise ValueError("Choose 1 to 100 attempts.")
        for duration in (delay, every):
            if type(duration) not in (int, float) or not 0 <= duration <= 31536000:
                raise ValueError("Delay and interval must be between zero and one year.")
        with self._transaction() as (db, now):
            if key is not None:
                row = db.execute("""SELECT id, brief, kind, attempts, delay, every
                    FROM jobs WHERE queue=? AND key=?""", (queue, key)).fetchone()
                if row:
                    if row[1:] != (brief, kind, attempts, delay, every):
                        raise ValueError("This key already names a different request in this queue.")
                    return _job(db, row["id"])
            return _insert(db, now, brief, kind, queue, key, attempts, delay, every)

    def claim(self, queue, worker, lease=60):
        """Take the oldest due job. Only this method returns the private lease token."""
        _check_queue(queue)
        _check_lease(lease)
        _label("worker name", worker)
        with self._transaction() as (db, now):
            row = db.execute("""SELECT id FROM jobs WHERE queue=? AND state='queued'
                AND available_at<=? AND NOT EXISTS (SELECT 1 FROM paused WHERE queue=?)
                ORDER BY available_at, rowid LIMIT 1""", (queue, now, queue)).fetchone()
            if not row:
                return None
            db.execute("""UPDATE jobs SET state='running', attempt=attempt+1, worker=?,
                token=?, lease_until=?, updated_at=?, progress=NULL, error=NULL
                WHERE id=?""", (worker, secrets.token_hex(32), now+lease, now, row["id"]))
            return _job(db, row["id"], claimed=True)

    def heartbeat(self, id, token, lease=60, progress=None):
        _check_lease(lease)
        with self._transaction() as (db, now):
            result = db.execute("""UPDATE jobs SET updated_at=?, lease_until=?, progress=COALESCE(?,progress)
                WHERE id=? AND token=? AND state='running'""", (now, now+lease, progress, id, token))
            return result.rowcount == 1

    def finish(self, id, token, state, *, artifact=None, feedback=None, error=None):
        """Record one attempt. A stale or cancelled claim can never publish its result."""
        if state not in ("done", "review", "failed"):
            raise ValueError("Finish with done, review or failed.")
        with self._transaction() as (db, now):
            job = db.execute("SELECT * FROM jobs WHERE id=? AND token=? AND state='running'",
                             (id, token)).fetchone()
            if not job:
                return False
            due = now
            if state == "failed" and job["attempt"] < job["attempts"]:
                state = "queued"
                due += min(300, 5 * 2 ** (job["attempt"] - 1))
                artifact = feedback = None
            db.execute("""UPDATE jobs SET state=?, updated_at=?, available_at=?, artifact=?,
                feedback=?, error=?, progress=NULL, token=NULL, lease_until=NULL WHERE id=?""",
                (state, now, due, artifact, feedback, error, id))
            if state == "done" and job["every"]:
                _insert(db, now, job["brief"], job["kind"], job["queue"], None,
                        job["attempts"], job["every"], job["every"], series=job["series"])
            return True

    def get(self, id):
        with self._transaction() as (db, _):
            return _job(db, id)

    def list(self, queue=None, limit=20):
        if queue is not None:
            _check_queue(queue)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("List 1 to 1000 jobs.")
        with self._transaction() as (db, _):
            rows = db.execute("""SELECT * FROM jobs WHERE (? IS NULL OR queue=?)
                ORDER BY rowid DESC LIMIT ?""", (queue, queue, limit))
            return [{k: row[k] for k in row.keys() if k not in ("token", "brief")} for row in rows]

    def cancel(self, id):
        """Cancel the active occurrence for any id in a series. Preserve completed history."""
        with self._transaction() as (db, now):
            job = _job(db, id)
            active = db.execute("""SELECT id FROM jobs WHERE series=?
                AND state IN ('queued','running')""", (job["series"],)).fetchone()
            if not active:
                return job
            db.execute("""UPDATE jobs SET state='cancelled', updated_at=?, token=NULL,
                lease_until=NULL, progress=NULL WHERE id=?""", (now, active["id"]))
            return _job(db, active["id"])

    def retry(self, id):
        """Give a failed job one new, independently tracked, non-recurring run."""
        with self._transaction() as (db, now):
            job = _job(db, id)
            if job["state"] != "failed":
                raise ValueError("Only a failed job can be retried.")
            prior = db.execute("SELECT id FROM jobs WHERE retry_of=?", (id,)).fetchone()
            if prior:
                return _job(db, prior["id"])
            return _insert(db, now, job["brief"], job["kind"], job["queue"], None,
                           job["attempts"], 0, 0, retry_of=id)

    def pause(self, queue):
        """Stop new claims. In-flight work may still finish."""
        _check_queue(queue)
        with self._transaction() as (db, _):
            db.execute("INSERT OR IGNORE INTO paused VALUES (?)", (queue,))
            return _stats(db, queue)

    def resume(self, queue):
        _check_queue(queue)
        with self._transaction() as (db, _):
            db.execute("DELETE FROM paused WHERE queue=?", (queue,))
            return _stats(db, queue)

    def stats(self, queue):
        _check_queue(queue)
        with self._transaction() as (db, _):
            return _stats(db, queue)
