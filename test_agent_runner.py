"""End-to-end tests for operator-selected, non-interactive CLI agents."""

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
import zipfile

from agent_runner import run_agent


def agent(script, repo=None, brief="Make the change"):
    return run_agent([sys.executable, "-B", "-c", textwrap.dedent(script)],
                     brief, "app", str(repo) if repo else None, "test-job", 2)


def git(repo, *args, data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test",
                           *args], cwd=repo, input=data, capture_output=True,
                          env=env, check=True).stdout


class AgentTests(unittest.TestCase):
    def test_new_project(self):
        brief = 'Text only: "$HOME" $(echo unsafe) && exit 99'
        with patch.dict(os.environ, {"GIT_DIR": "outside", "BLOODY_API_KEY": "test-key"}):
            result = agent("""
                import os, sys
                from pathlib import Path
                assert not any(key.startswith('GIT_') for key in os.environ)
                assert 'BLOODY_API_KEY' not in os.environ
                assert os.environ['BLOODY_JOB_ID'] == 'test-job'
                assert os.environ['BLOODY_ATTEMPT'] == '2'
                Path('.gitignore').write_text('build/\\n')
                Path('build').mkdir()
                Path('build/ignored').write_text('ignored')
                Path('src').mkdir()
                Path('src/run').write_text(sys.stdin.read())
                Path('src/run').chmod(0o755)
            """, brief=brief)
        with zipfile.ZipFile(io.BytesIO(result)) as z:
            self.assertEqual(z.namelist(), [".gitignore", "src/run"])
            self.assertTrue(z.read("src/run").decode().endswith(brief + "\n"))
            self.assertEqual(z.getinfo("src/run").external_attr >> 16, 0o100755)

    def test_local_head_and_binary_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            git(repo, "init", "-q")
            (repo / ".gitignore").write_text("*.log\n")
            (repo / "data.bin").write_bytes(b"\0base")
            (repo / "old").write_text("old")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "Initial")
            (repo / "second").write_text("second")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "Second")
            base = git(repo, "rev-parse", "HEAD")
            (repo / "second").write_text("dirty")
            (repo / "private").write_text("not committed")
            result = agent("""
                from pathlib import Path
                import subprocess
                def git(*args):
                    return subprocess.check_output(['git', '-c', 'user.name=Test',
                        '-c', 'user.email=test@example.test', *args])
                assert not git('remote')
                assert not Path('.git/objects/info/alternates').exists()
                assert git('rev-list','--count','HEAD').strip() == b'1'
                assert Path('second').read_text() == 'second'
                assert not Path('private').exists()
                Path('data.bin').write_bytes(b'\\x00new')
                git('commit','-qam','Modify binary')
                Path('old').unlink()
                Path('second').write_text('edit')
                Path('added').write_text('staged')
                git('add','added')
                Path('extra').write_text('untracked')
                Path('ignored.log').write_text('excluded')
            """, repo)
            self.assertEqual(git(repo, "rev-parse", "HEAD"), base)
            self.assertEqual((repo / "second").read_text(), "dirty")
            self.assertEqual((repo / "data.bin").read_bytes(), b"\0base")
            self.assertEqual((repo / "private").read_text(), "not committed")
            self.assertTrue((repo / "old").exists())
            self.assertFalse((repo / "added").exists())
            with zipfile.ZipFile(io.BytesIO(result)) as z:
                self.assertEqual(set(z.namelist()), {"BASE_COMMIT", "changes.patch"})
                self.assertEqual(z.read("BASE_COMMIT"), base)
                change = z.read("changes.patch")
            git(repo, "restore", "second")
            git(repo, "apply", "--binary", "--check", "-", data=change)
            git(repo, "apply", "--binary", "-", data=change)
            self.assertEqual((repo / "data.bin").read_bytes(), b"\0new")
            self.assertEqual((repo / "second").read_text(), "edit")
            self.assertEqual((repo / "added").read_text(), "staged")
            self.assertEqual((repo / "extra").read_text(), "untracked")
            self.assertFalse((repo / "old").exists())
            self.assertFalse((repo / "ignored.log").exists())

    def test_no_result_and_failed_commands(self):
        with self.assertRaisesRegex(ValueError, "no project changes"):
            agent("pass")
        with self.assertRaisesRegex(ValueError, "^The coding agent exited with status 7.$"):
            agent("import sys; print('sensitive',file=sys.stderr); sys.exit(7)")
        with self.assertRaises(ValueError):
            run_agent(["./untrusted"], "brief", "app", None, "job", 1)
        with self.assertRaises(ValueError):
            agent("pass", repo="missing-repository")
        with self.assertRaises(ValueError):
            agent("import shutil; shutil.rmtree('.git'); open('result', 'w').close()")

    def test_reject_unsafe_files(self):
        for script in (
            "Path('link').symlink_to('target')",
            "Path('.env').write_text('secret')",
            "Path('.ssh').mkdir(); Path('.ssh/key').touch()",
            "Path('a').touch(); Path('A').touch()",
            "Path('NUL.txt').touch()",
            "Path('a').touch(); Path('b').hardlink_to('a')",
            "Path('outside\\\\file').touch()",
        ):
            with self.subTest(script=script), self.assertRaises(ValueError):
                agent("from pathlib import Path; " + script)

    def test_output_limits(self):
        with patch("agent_runner.MAX_BYTES", 8), self.assertRaises(ValueError):
            agent("open('a','w').write('a' * 9)")
        with patch("agent_runner.MAX_FILES", 1), self.assertRaises(ValueError):
            agent("open('a','w').close(); open('b','w').close()")


if __name__ == "__main__":
    unittest.main()
