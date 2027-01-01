"""Run an operator-selected, trusted coding agent in a disposable Git workspace."""

import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import zipfile


MAX_BYTES = 16 * 1024 * 1024
MAX_FILES = 1000
SAFE_DOTFILES = {".gitignore", ".gitattributes", ".editorconfig"}
DEVICES = {"nul", "con", "aux", "prn"} | {f"{p}{i}" for p in ("com", "lpt") for i in range(10)}


def _git(work, env, *args, limit=MAX_BYTES):
    # No global filters, templates, protocol rewrites or interactive prompts.
    config = dict(env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                  GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
                  GIT_CEILING_DIRECTORIES=str(work.parent))
    with subprocess.Popen(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=work,
                          env=config, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        data = proc.stdout.read(limit + 1)
        if len(data) > limit:
            proc.kill()
            raise ValueError("Agent output exceeds the export limit.")
        if proc.wait():
            raise ValueError("Git couldn't prepare or collect the local workspace.")
    return data


def _check_path(name, fresh):
    parts = name.split("/")
    for index, part in enumerate(parts):
        allowed_dotfile = index == len(parts) - 1 and part in SAFE_DOTFILES
        if (not part or part.endswith((".", " ")) or not part.isprintable()
                or any(c in part for c in '\\:<>"|?*')
                or part.casefold().split(".")[0] in DEVICES or part.casefold() == ".git"
                or part.casefold().startswith(".env")
                or (fresh and part.startswith(".") and not allowed_dotfile)):
            raise ValueError("Agent produced an unsafe or hidden filename.")


def _paths(work, env, base):
    # Account for edits both before and after the agent's latest commit.
    def git(*args):
        return _git(work, env, *args, limit=1024 * 1024)

    names = git("ls-files", "-z", "--others", "--exclude-standard")
    if base:
        names += git("diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                     "--name-only", "-z", base, "--")
    else:
        names += git("ls-files", "-z", "--cached")
    paths = sorted(set(names.decode("utf-8").split("\0")) - {""})
    if not paths:
        raise ValueError("The agent left no project changes.")
    if len(paths) > MAX_FILES or len({p.casefold() for p in paths}) != len(paths):
        raise ValueError("Too many files or conflicting filenames.")
    total = 0
    for name in paths:
        _check_path(name, not base)
        path = work / name
        if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(work)):
            raise ValueError("The agent left a symlink in an output path.")
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            if base:  # A tracked deletion.
                continue
            raise ValueError("A generated file is missing.") from None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Only ordinary files can be exported.")
        total += info.st_size
        if total > MAX_BYTES:
            raise ValueError("Agent output exceeds the export limit.")
    return paths


def _collect(work, env, base):
    names = _paths(work, env, base)
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        if base:
            _git(work, env, "add", "-A", "--", ".")
            patch = _git(work, env, "diff", "--cached", "--binary", "--full-index",
                         "--no-renames", "--no-ext-diff", "--no-textconv", base, "--")
            if not patch:
                raise ValueError("The agent left no project changes.")
            bundle.writestr("BASE_COMMIT", base + "\n")
            bundle.writestr("changes.patch", patch)
        else:
            remaining = MAX_BYTES
            for name in names:
                with (work / name).open("rb") as source:
                    data = source.read(remaining + 1)
                    remaining -= len(data)
                    if remaining < 0:
                        raise ValueError("Agent output exceeds the export limit.")
                    entry = zipfile.ZipInfo(name)
                    mode = os.fstat(source.fileno()).st_mode
                    entry.external_attr = (0o100755 if mode & 0o111 else 0o100644) << 16
                    bundle.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    return result.getvalue()


def run_agent(argv: list[str], brief: str, kind: str, repo: str | None,
              job_id: str, attempt: int, guidance: str = "") -> bytes:
    """The supervisor owns the process group and timeout. No shell is involved."""
    if (not isinstance(argv, (list, tuple)) or not argv
            or any(not isinstance(arg, str) or "\0" in arg for arg in argv)
            or ("/" in argv[0] and not os.path.isabs(argv[0]))):
        raise ValueError("Set an absolute agent executable or a command on PATH.")
    command = shutil.which(argv[0])
    if not command:
        raise ValueError("Can't find the configured agent executable.")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")
           and k not in {"BLOODY_API_KEY", "OLDPWD"}}
    try:
        with tempfile.TemporaryDirectory(prefix="agent-", dir=Path.cwd()) as temp:
            work = Path(temp)
            env.update(PWD=str(work), BLOODY_JOB_ID=job_id, BLOODY_ATTEMPT=str(attempt))
            base = None
            if repo is not None:
                source = Path(repo).resolve(strict=True)
                if not source.is_dir():
                    raise ValueError("Choose a local Git repository.")
                _git(work, env, "clone", "--no-local", "--depth=1", "--no-tags",
                     "--single-branch", "--", str(source), ".")
                _git(work, env, "remote", "remove", "origin")
                base = _git(work, env, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
            else:
                _git(work, env, "init", "-q")
            git_dir = work / ".git"
            original = git_dir.lstat()
            target = f"Update the existing project at {base}." if base else "Create a new project."
            shared = f"\n\nShared AGENTS.md instructions:\n{guidance}" if guidance else ""
            instructions = (
                f"{target} Project type: {kind}. Work unattended in the current directory. "
                "Follow applicable AGENTS.md instructions. Write the requested files and check "
                "your work. Keep secrets out of the result. Do not push or publish. "
                "Leave the final changes in the working tree." + shared + "\n\nBrief:\n" + brief + "\n"
            )
            result = subprocess.run([os.path.abspath(command), *argv[1:]], cwd=work, env=env,
                                    input=instructions.encode(), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            if result.returncode:
                raise ValueError(f"The coding agent exited with status {result.returncode}.")
            if not os.path.samestat(original, git_dir.lstat()):
                raise ValueError("The agent replaced the workspace metadata.")
            return _collect(work, env, base)
    except (OSError, UnicodeError, RuntimeError, subprocess.SubprocessError):
        raise ValueError("Can't prepare the workspace, run the agent or collect its output.") from None
