"""Loopback-only studio. Jobs and model output live in memory until eviction or exit."""

import json
import re
import secrets
from concurrent.futures import Future, TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock, Thread


MAX_BODY = 64 * 1024
MAX_JOBS = 8
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def safe_error(exc):
    if isinstance(exc, ValueError) and str(exc).strip():
        return str(exc)[:500]
    return "The factory couldn't finish this request. Please try again."


class Studio(ThreadingHTTPServer):
    def __init__(self, port, model, base, plan_fn, build_fn, zip_fn):
        self.plan_fn, self.build_fn, self.zip_fn = plan_fn, build_fn, zip_fn
        self.config = dict(model=model, base=base, token=secrets.token_hex(32))
        self.jobs = {}
        self.lock = Lock()
        self.slots = BoundedSemaphore(2)
        self.connections = BoundedSemaphore(12)
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.host

    def process_request(self, request, client_address):
        self.connections.acquire()
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        # Never log submitted briefs, generated text or request headers.
        pass

    def start(self, fn):
        if not self.slots.acquire(blocking=False):
            raise Problem(429, "Two jobs are already running. Try again shortly.")

        def run():
            try:
                fn()
            finally:
                self.slots.release()

        try:
            Thread(target=run, daemon=True).start()
        except Exception:
            self.slots.release()
            raise

    def plan(self, brief, kind, demo):
        if (not isinstance(brief, str) or not isinstance(kind, str)
                or type(demo) is not bool or not kind.strip() or len(kind) > 80):
            raise Problem(400, "Provide a brief, a project kind and a demo flag.")
        future = Future()

        def create():
            try:
                future.set_result(self.plan_fn(brief, kind, demo))
            except Exception as exc:
                future.set_exception(exc)

        self.start(create)
        try:
            plan = future.result(timeout=120)
        except FutureTimeout:
            raise Problem(504, "Planning timed out. Try a shorter brief.") from None
        key = secrets.token_hex(16)
        with self.lock:
            if len(self.jobs) >= MAX_JOBS:
                oldest = next(k for k, v in self.jobs.items() if v[1].get("status") != "building")
                del self.jobs[oldest]
            self.jobs[key] = ((brief, kind, demo, plan), {})
        return {"id": key, "plan": plan}

    def job(self, key):
        if not isinstance(key, str) or key not in self.jobs:
            raise Problem(404, "This job is unavailable. Start a new plan.")
        return self.jobs[key]

    def build(self, key):
        def progress(message, completed, total):
            with self.lock:
                state.update(progress=message, completed=completed, total=total)

        def create():
            try:
                files, review = self.build_fn(*args, progress)
                with self.lock:
                    state.update(status="done", progress="Complete", completed=state["total"],
                                 files=files, review=review)
            except Exception as exc:
                with self.lock:
                    state.update(status="error", error=safe_error(exc))

        with self.lock:
            args, state = self.job(key)
            if state:
                raise Problem(409, "This plan has already been started.")
            total = len(args[3]["files"])
            self.start(create)
            state.update(status="building", progress="Starting", completed=0, total=total)
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def reply(self, status, data, mime="application/json"):
        if mime == "application/json":
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "same-origin")
        if mime == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="bloody-factory.zip"')
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {"error": "Unsupported HTTP request."})

    def check_origin(self):
        origin = self.headers.get_all("Origin", [])
        if (self.headers.get_all("Host") != [self.server.host]
                or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")
                or (origin and origin != [self.server.origin])):
            raise Problem(403, "Use the local studio address.")
        if self.command == "POST":
            tokens = self.headers.get_all("X-Factory-Token", [])
            if (not origin or len(tokens) != 1 or not tokens[0].isascii()
                    or not secrets.compare_digest(tokens[0], self.server.config["token"])):
                raise Problem(403, "Reload the studio and try again.")

    def read_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            raise Problem(400, "Provide a single content length.")
        size = int(lengths[0])
        if size > MAX_BODY:
            raise Problem(413, "The request exceeds 64 KiB.")
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "Send JSON.")
        try:
            data = self.rfile.read(size)
            if len(data) != size:
                raise ValueError
            body = json.loads(data.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
            return body
        except (ValueError, RecursionError):
            raise Problem(400, "Send a valid JSON object.") from None

    def dispatch(self):
        self.check_origin()
        if self.command == "POST":
            body = self.read_body()
            if self.path == "/api/plan":
                result = self.server.plan(body.get("brief"), body.get("kind"), body.get("demo"))
                return self.reply(200, result)
            if self.path == "/api/build":
                return self.reply(202, self.server.build(body.get("id")))
        elif self.path == "/":
            page = Path(__file__).with_name("studio.html").read_bytes()
            return self.reply(200, page, "text/html; charset=utf-8")
        elif self.path == "/api/config":
            return self.reply(200, self.server.config)
        elif match := re.fullmatch(r"/api/jobs/([a-f0-9]{32})(/download\.zip)?", self.path):
            with self.server.lock:
                state = self.server.job(match[1])[1].copy()
            if not state:
                raise Problem(409, "Start the build first.")
            if match[2]:
                if state["status"] != "done":
                    raise Problem(409, "The download isn't ready.")
                return self.reply(200, self.server.zip_fn(state["files"]), "application/zip")
            return self.reply(200, state)
        raise Problem(404, "Unknown studio address.")

    def do_GET(self):
        try:
            self.dispatch()
        except Problem as exc:
            self.reply(exc.status, {"error": str(exc)})
        except Exception as exc:
            self.reply(400 if isinstance(exc, ValueError) else 500, {"error": safe_error(exc)})

    do_POST = do_GET


def serve(port: int, model: str | None, base: str | None, plan_fn, build_fn, zip_fn):
    with Studio(port, model, base, plan_fn, build_fn, zip_fn) as server:
        print(f"Open {server.origin}/ in your browser. Press Ctrl+C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
