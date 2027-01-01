"""Bloody Factory driver. A model supplies text, Blood controls the contracts."""

import argparse
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile

import demo
from provider import Client, ProviderError


ENGINE = Path(__file__).resolve().parent / "build" / "factory-engine"
DEFAULT_BASE = "http://127.0.0.1:11434/v1"
LIMIT = 512 * 1024


def engine(stage, data):
    try:
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise ValueError("Provide valid UTF-8 text.") from None
    if len(payload) > 8 * 1024 * 1024:
        raise ValueError("The engine input exceeds 8 MiB.")
    try:
        run = subprocess.run([ENGINE, stage], input=payload, capture_output=True,
                             timeout=10, env={})
    except OSError:
        raise ValueError("Can't launch the Blood engine. Run make first.") from None
    except subprocess.TimeoutExpired:
        raise ValueError("The Blood engine timed out.") from None
    if run.returncode:
        reason = run.stderr.decode(errors="replace").strip() if run.returncode == 1 else ""
        raise ValueError(reason[:500] or "The Blood engine couldn't complete this stage.")
    return run.stdout.decode().strip()


def archive(files):
    """Export a validated manifest as inert data. No model-selected host path is opened."""
    manifest = [{"path": p, "purpose": "Export"} for p in files]
    engine("validate", {"title": "Project", "files": manifest})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as bundle:
        for path, content in files.items():
            entry = zipfile.ZipInfo(path)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, content.encode(), compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def request(backend, stage, context):
    prompt = engine(stage, context)
    if backend is None:
        raise ValueError("Set BLOODY_MODEL and restart, or try the offline demo.")
    try:
        return backend.ask(prompt, context)
    except ProviderError as exc:
        raise ValueError(str(exc)) from None


def accept_file(answer, path, files):
    text = answer.get("content")
    if (set(answer) != {"content"} or not isinstance(text, str)
            or not text.strip() or "\0" in text):
        raise ValueError(f"Expected non-empty text for {path}. Try a smaller brief.")
    size = len(text.encode())
    if size > 128 * 1024:
        raise ValueError(f"{path} exceeds 128 KiB. Try a smaller file.")
    if size + sum(len(v.encode()) for k, v in files.items() if k != path) > LIMIT:
        raise ValueError("Project exceeds 512 KiB. Narrow the brief.")
    files[path] = text


class Factory:
    def __init__(self, backend=None):
        self.backend = backend

    def plan(self, brief, kind, offline):
        if offline:
            plan = demo.PLAN
        else:
            if not brief.strip() or len(brief) > 6000:
                raise ValueError("Write a brief of 1 to 6000 characters.")
            plan = request(self.backend, "plan", {"brief": brief, "kind": kind})
        engine("validate", plan)
        return plan

    def build(self, brief, kind, offline, plan, progress):
        engine("validate", plan)
        if offline:
            if plan != demo.PLAN:
                raise ValueError("Start a fresh demo plan.")
            brief, kind = demo.BRIEF, "website"
        files = {}
        context = dict(brief=brief, kind=kind, plan=plan, files=files)
        total = len(plan["files"])

        def write(stage, path, **extra):
            task = dict(context, target=path, **extra)
            if offline:
                engine(stage, task)
                answer = {"content": demo.FILES[path]}
            else:
                answer = request(self.backend, stage, task)
            accept_file(answer, path, files)

        def review():
            if offline:
                engine("review", context)
                result = dict(verdict="pass", paths=[], feedback="Offline example. No AI review was run.")
            else:
                result = request(self.backend, "review", context)
            engine("check-review", dict(plan=plan, review=result))
            return result

        for spec in plan["files"]:
            path = spec["path"]
            progress("Creating " + path, len(files), total)
            write("make", path)
        progress("Checking the project", total, total)
        result = review()
        if result["verdict"] == "revise":
            # Make at most one repair pass. Surface unresolved issues to the author.
            count = len(result["paths"])
            for index, path in enumerate(result["paths"]):
                progress("Revising " + path, total + index, total + count)
                write("revise", path, feedback=result["feedback"])
            progress("Checking the revisions", total + count, total + count)
            result = review()
        return files, result


def save(path, data):
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        raise ValueError(f"{path} already exists. Choose another output name.") from None


def main():
    import worker
    parser = argparse.ArgumentParser(description="Queue work for coding agents and run persistent workers.")
    cmd = parser.add_subparsers(dest="command", required=True)
    worker.options(cmd)
    studio = cmd.add_parser("studio", help="open a local studio server")
    studio.add_argument("--port", type=int, default=8765)
    create = cmd.add_parser("create", help="plan and generate with the configured model")
    create.add_argument("brief", help="project brief, or - for standard input")
    create.add_argument("--kind", default="auto", help="e.g. website, app, document, design, data, system")
    create.add_argument("--yes", "-y", action="store_true", help="build without a confirmation prompt")
    create.add_argument("--plan-only", action="store_true", help="print the plan as JSON and stop")
    example = cmd.add_parser("demo", help="export the fixed offline example")
    for sub in (create, example):
        sub.add_argument("-o", "--output", type=Path, default=Path("bloody-factory.zip"))

    args = parser.parse_args()
    if hasattr(args, "handler"):
        return args.handler(args)
    offline = args.command == "demo"
    model = os.getenv("BLOODY_MODEL", "").strip()
    base = os.getenv("BLOODY_BASE_URL", DEFAULT_BASE)
    backend = None
    if model and not offline:
        backend = Client(base, model, os.getenv("BLOODY_API_KEY", ""))
    factory = Factory(backend)
    if args.command == "studio":
        from studio import serve
        if not 0 <= args.port <= 65535:
            raise ValueError("Choose a port between 0 and 65535.")
        serve(args.port, model or None, base if model else None, factory.plan, factory.build, archive)
        return 0

    if offline:
        print("Fixed example. No model calls.")
        brief, kind = demo.BRIEF, "website"
    else:
        brief, kind = args.brief, args.kind
        if brief == "-":
            if not args.yes and not args.plan_only:
                raise ValueError("For standard input, choose --plan-only or --yes.")
            brief = sys.stdin.read(6001)
    if (offline or not args.plan_only) and os.path.lexists(args.output):
        raise ValueError(f"{args.output} already exists. Choose another output name.")
    plan = factory.plan(brief, kind, offline)
    if not offline and args.plan_only:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    print(plan["title"])
    for spec in plan["files"]:
        print(f"  {spec['path']}  {spec['purpose']}")
    if not offline and not args.yes:
        if input("Generate these files and review them? [y/N] ").strip().lower() not in ("y", "yes"):
            return 0
    files, review = factory.build(brief, kind, offline, plan,
                                  lambda message, *_: print(message, flush=True))
    save(args.output, archive(files))
    print("Saved", args.output)
    if not offline:
        print("Model review:", review["verdict"])
    if review["feedback"]:
        print(review["feedback"])
    return 3 if review["verdict"] == "revise" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit("Cancelled.")
    except (ValueError, ProviderError, OSError, sqlite3.Error) as exc:
        sys.exit(str(exc))
