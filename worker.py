"""One persistent queue consumer. Each attempt gets its own child process group."""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from jobstore import Store


LEASE = 30


def output(record):
    print(json.dumps(record, separators=(",", ":"), allow_nan=False), flush=True)


def options(commands):
    def command(name, help_text, queue=False):
        parser = commands.add_parser(name, help=help_text)
        parser.set_defaults(handler=dispatch)
        if queue:
            parser.add_argument("--queue", default="default", help="worker pool (default: default)")
        return parser

    submit = command("submit", "queue a brief for unattended execution", True)
    submit.add_argument("brief", help="brief or - to read standard input")
    submit.add_argument("--kind", default="auto")
    submit.add_argument("--key", help="deduplicate submissions in this queue")
    submit.add_argument("--attempts", type=int, default=3, help="total tries per job")
    submit.add_argument("--delay", type=int, default=0, help="wait this many seconds before the first run")
    submit.add_argument("--every", type=int, default=0, help="repeat this many seconds after each success")
    work = command("worker", "run a persistent worker for a queue", True)
    work.add_argument("--once", action="store_true", help="process at most one due job and exit")
    work.add_argument("--timeout", type=float, default=1800, help="seconds per attempt")
    work.add_argument("--poll", type=float, default=2, help="seconds between idle polls")
    work.add_argument("--repo", help="local Git checkout to copy for each CLI agent run")
    work.add_argument("--instructions", help="shared UTF-8 AGENTS.md to include in CLI agent prompts")
    mode = work.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="process the fixed demo brief only")
    mode.add_argument("--agent", nargs=argparse.REMAINDER, metavar="COMMAND",
                      help="trusted coding agent command and arguments, must come last")
    jobs = command("jobs", "list recent jobs")
    jobs.add_argument("--queue", help="only show this queue")
    jobs.add_argument("--limit", type=int, default=20)
    for name, description in (("stats", "show queue counts and pause state"),
                              ("pause", "stop new claims"), ("resume", "allow new claims")):
        command(name, description, True)
    for name, description in (("show", "show a job and its feedback"),
                              ("cancel", "stop a job or its recurring series"),
                              ("retry", "retry a failed job as a new one-off job")):
        command(name, description).add_argument("id")
    export = command("export", "copy a finished ZIP without overwriting an existing file")
    export.add_argument("id")
    export.add_argument("-o", "--output", type=Path, required=True)


def dispatch(args):
    from factory import save

    os.umask(0o077)
    home = os.environ.get("BLOODY_HOME") or Path.home() / ".local/state/bloody-factory"
    store = Store(Path(home).expanduser())
    command = args.command
    if command == "worker":
        return consume(store, args)
    if command == "submit":
        brief = sys.stdin.read(6001) if args.brief == "-" else args.brief
        job = store.submit(brief, args.kind, args.queue, key=args.key, attempts=args.attempts,
                           delay=args.delay, every=args.every)
        # Keep submitted text out of scheduler logs. It remains available via show.
        output({k: job[k] for k in ("id", "queue", "state", "series", "available_at")})
    elif command == "jobs":
        output(store.list(args.queue, args.limit))
    elif command in ("pause", "resume", "stats"):
        output(getattr(store, command)(args.queue))
    elif command == "export":
        job = store.get(args.id)
        name = job["artifact"]
        if job["state"] not in ("done", "review") or not name or Path(name).name != name:
            raise ValueError("This job has no downloadable result.")
        path = store.directory / "artifacts" / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("The job's archive is missing.")
        save(args.output, path.read_bytes())
        output({"id": args.id, "state": job["state"], "path": str(args.output)})
    else:
        operation = store.get if command == "show" else getattr(store, command)
        output(operation(args.id))
    return 0


def model_client():
    from factory import DEFAULT_BASE
    from provider import Client

    model = os.environ.get("BLOODY_MODEL", "").strip()
    if not model:
        raise ValueError("Configure BLOODY_MODEL, specify --agent or use --demo.")
    return Client(os.environ.get("BLOODY_BASE_URL", DEFAULT_BASE), model,
                  os.environ.get("BLOODY_API_KEY", ""))


def configure(args):
    from factory import ENGINE

    if os.name != "posix":
        raise ValueError("Workers require a POSIX host.")
    if not 0.05 <= args.poll <= 3600 or not 0.1 <= args.timeout <= 86400:
        raise ValueError("Choose a poll interval of 0.05 to 3600s and timeout of 0.1 to 86400s.")
    argv = args.agent
    if argv is None and not args.demo and "BLOODY_AGENT" in os.environ:
        try:
            argv = json.loads(os.environ["BLOODY_AGENT"])
            if not isinstance(argv, list):
                raise ValueError
        except (ValueError, RecursionError):
            raise ValueError("BLOODY_AGENT must be a JSON array of command arguments.") from None
    repo = args.repo or (None if args.demo else os.environ.get("BLOODY_REPO"))
    guidance = args.instructions or (None if args.demo else os.environ.get("BLOODY_INSTRUCTIONS"))
    if argv is not None:
        if guidance:
            guidance = str(Path(guidance).expanduser().absolute())
            instructions(guidance)
        if (not isinstance(argv, list) or not argv or any(
                not isinstance(arg, str) or "\0" in arg for arg in argv)):
            raise ValueError("Provide a trusted agent command followed by its arguments.")
        binary = shutil.which(argv[0])
        if not binary or not shutil.which("git"):
            raise ValueError("Install Git and the configured agent executable first.")
        argv[0] = os.path.abspath(binary)
        if repo:
            repo = str(Path(repo).expanduser().resolve(strict=True))
            if not (Path(repo) / ".git").exists():
                raise ValueError("Choose the root of a local Git checkout.")
    else:
        if repo or guidance:
            raise ValueError("A checkout or shared instructions file needs a CLI agent.")
        if not os.access(ENGINE, os.X_OK):
            raise ValueError("Build the model engine with make first.")
        if not args.demo:
            model_client()
    return {"argv": argv, "repo": repo, "demo": args.demo, "guidance": guidance}


def instructions(path):
    if not path:
        return ""
    if not Path(path).is_file():
        raise ValueError("Choose a readable AGENTS.md file.")
    with open(path, "rb") as source:
        data = source.read(32769)
    if len(data) > 32768 or not data.strip() or b"\0" in data:
        raise ValueError("Shared instructions must contain 1 to 32768 bytes of UTF-8 text.")
    return data.decode("utf-8")


def progress(message, *_):
    Path("progress.tmp").write_text(message, encoding="utf-8")
    os.replace("progress.tmp", "progress")


def run_task(job, config):
    from factory import Factory, archive
    import demo

    if config["argv"]:
        from agent_runner import run_agent
        progress("Running coding agent")
        data = run_agent(config["argv"], job["brief"], job["kind"], config["repo"],
                         job["id"], job["attempt"], instructions(config["guidance"]))
        return data, "done", "Agent exited successfully. Inspect the changes before use."

    offline = config["demo"]
    if offline and job["brief"].strip() != demo.BRIEF:
        raise ValueError("Demo workers accept only the fixed demo brief.")
    factory = Factory(None if offline else model_client())
    task = (job["brief"], job["kind"], offline)
    progress("Planning")
    plan = factory.plan(*task)
    files, review = factory.build(*task, plan, progress)
    state = "review" if review["verdict"] != "pass" else "done"
    notes = "\n".join(filter(None, (review["feedback"], ", ".join(review["paths"]))))
    return archive(files), state, notes


def child():
    # A supervisor lost to SIGKILL cannot clean up its own child. Watch for
    # reparenting so abandoned attempts stop even outside a service manager.
    def watch(parent):
        while os.getppid() == parent:
            time.sleep(0.5)
        os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=watch, args=(int(sys.argv[1]),), daemon=True).start()
    try:
        job, config = json.load(sys.stdin)
        data, state, feedback = run_task(job, config)
        with open("output.zip", "xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        result = dict(state=state, feedback=feedback)
    except ValueError as exc:
        result = dict(state="failed", error=str(exc)[:500])
    except Exception as exc:
        result = dict(state="failed", error=f"Attempt failed ({type(exc).__name__}).")
    Path("report.json").write_text(json.dumps(result), encoding="utf-8")


def stop_group(process):
    # Stop descendants that remain in the job's process group, even after
    # the main agent exits. Never send a signal to the supervisor's group.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def supervise(store, job, config, work, timeout):
    identifier, token = job["id"], job["token"]
    # The child gets no lease token and no database handle.
    task = {k: job[k] for k in ("id", "brief", "kind", "attempt")}
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", dir=work) as incoming:
        json.dump([task, config], incoming)
        incoming.seek(0)
        env = os.environ.copy()
        for key in ("BLOODY_HOME", "BLOODY_REPO", "BLOODY_AGENT", "BLOODY_INSTRUCTIONS"):
            env.pop(key, None)
        env["PYTHONUTF8"] = "1"
        if config["argv"] or config["demo"]:
            env.pop("BLOODY_API_KEY", None)
        process = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), str(os.getpid())],
                                   cwd=work, env=env, stdin=incoming, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"state": "failed", "error": "Job timed out."}
                try:
                    process.wait(timeout=min(1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    path = work / "progress"
                    status = path.read_text(encoding="utf-8") if path.exists() else None
                    if not store.heartbeat(identifier, token, LEASE, status):
                        return None
        finally:
            stop_group(process)
    report = work / "report.json"
    if process.returncode or not report.is_file():
        return {"state": "failed", "error": "Worker subprocess stopped unexpectedly."}
    return json.loads(report.read_text(encoding="utf-8"))


def execute(store, job, config, timeout):
    identifier, token = job["id"], job["token"]
    artifacts = store.directory / "artifacts"
    target = None
    try:
        with tempfile.TemporaryDirectory(prefix="attempt-", dir=store.directory) as tmp:
            work = Path(tmp)
            result = supervise(store, job, config, work, timeout)
            if result is None:
                return
            if result["state"] in ("done", "review"):
                artifacts.mkdir(exist_ok=True)
                name = f"{identifier}-{uuid.uuid4().hex}.zip"
                target = artifacts / name
                os.replace(work / "output.zip", target)
                result["artifact"] = name
    except (OSError, ValueError) as exc:
        result = {"state": "failed", "error": f"Worker I/O failed ({type(exc).__name__})."}
    # Only the current owner can attach a result. A cancelled or expired
    # attempt cannot replace the winning worker's ZIP.
    accepted = store.finish(identifier, token, **result)
    if target and (not accepted or not result.get("artifact")):
        target.unlink(missing_ok=True)


def consume(store, args):
    config = configure(args)
    worker = f"{socket.gethostname()[:100]}-{os.getpid()}"
    draining = threading.Event()

    def drain(*_):
        draining.set()

    signal.signal(signal.SIGTERM, drain)
    signal.signal(signal.SIGINT, drain)
    while not draining.is_set():
        job = store.claim(args.queue, worker, LEASE)
        if not job:
            if args.once:
                return 0
            draining.wait(args.poll)
            continue
        summary = {k: job[k] for k in ("id", "queue", "attempt", "worker")}
        output(dict(summary, state="running"))
        execute(store, job, config, args.timeout)
        state = store.get(job["id"])["state"]
        output(dict(summary, state=state))
        if args.once:
            return 0 if state == "done" else 3 if state == "review" else 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdigit() or os.getpgrp() != os.getpid():
        sys.exit("Run python3 factory.py worker instead.")
    child()
