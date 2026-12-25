"""The repo's own scripts: test-parallel.sh, the publisher, both dragon-sync halves, the self-test list.

Everything runs in temporary folders with stand-ins for uv, ssh and rsync; nothing reaches a network
or the real repo. ``tools/publish`` is not part of the public copy, so its tests skip there.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASH = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
PUBLISHER = ROOT / "tools" / "publish" / "make_public.py"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


class ScriptCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="adp-repo-tools-")
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def env(self, **extra):
        return {"PATH": f"{self.bin}:{SYSTEM_PATH}", "HOME": str(self.tmp), "TMPDIR": str(self.tmp),
                **{key: str(value) for key, value in extra.items()}}


class TestParallelTests(ScriptCase):
    """tools/test-parallel.sh on a small stand-in repo; uv is replaced by this Python."""

    OK = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"
    FAILS = OK + "    def test_b(self): self.fail('x')\n"
    CRASHES = "import os\nos._exit(3)\n"
    KILLED = "import os\nos.kill(os.getppid(), 9)\n"           # takes the job's own shell with it

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        for folder in ("tools", "tests/pi", "toolkit/stars/2026-10-06/analysis"):
            (self.repo / folder).mkdir(parents=True)
        (self.repo / "tests" / "__init__.py").touch()
        (self.repo / "tests" / "pi" / "__init__.py").touch()
        shutil.copy2(ROOT / "tools" / "test-parallel.sh", self.repo / "tools")
        self.stub("uv", '#!/bin/bash\nwhile [[ $1 != python ]] || [[ $2 != -m ]]; do shift; done\n'
                        f'shift\nexec "{sys.executable}" "$@"\n')

    def modules(self, **sources):
        for name, source in sources.items():
            (self.repo / "tests" / "pi" / f"test_{name}.py").write_text(source, encoding="utf-8")

    def run_it(self, *args, **env):
        return subprocess.run([BASH, str(self.repo / "tools" / "test-parallel.sh"), *args],
                              capture_output=True, text=True, timeout=60, env={**self.env(), **env})

    def test_a_passing_run(self):
        self.modules(a=self.OK, b=self.OK)
        run = self.run_it("pi")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.splitlines()[0], "pi: ran 2, skipped 0, failed 0")
        self.assertNotIn("FAILED", run.stdout)

    def test_a_crashed_module_is_counted(self):
        self.modules(ok=self.OK, bad=self.FAILS, crash=self.CRASHES, syntax="def broken(:\n")
        run = self.run_it("pi")
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("failed 3\n", run.stdout)                # one failing test, two dead modules
        self.assertEqual(sorted(line for line in run.stdout.splitlines() if line.startswith("FAILED")),
                         ["FAILED pi:test_bad", "FAILED pi:test_crash", "FAILED pi:test_syntax"])

    def test_a_module_killed_with_its_shell_is_counted(self):
        self.modules(killed=self.KILLED)
        run = self.run_it("pi", "1")
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("pi: ran 0, skipped 0, failed 1\n", run.stdout)
        self.assertIn("FAILED pi:test_killed\n", run.stdout)

    @unittest.skipIf(sys.version_info < (3, 12), "older unittest exits 0 when no test ran")
    def test_a_module_without_tests_is_a_failure(self):
        self.modules(ok=self.OK, empty="import unittest\n")
        run = self.run_it("pi")
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("pi: ran 1, skipped 0, failed 1\n", run.stdout)
        self.assertIn("FAILED pi:test_empty\n", run.stdout)

    def test_a_module_of_skipped_tests_is_not_a_failure(self):
        self.modules(skips="import unittest\n@unittest.skip('no')\n" + self.OK.split("\n", 1)[1])
        run = self.run_it("pi")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("skipped 1, failed 0\n", run.stdout)

    def test_the_toolkit_suite_is_counted_on_its_own(self):
        self.modules(ok=self.OK)
        (self.repo / "toolkit/stars/2026-10-06/analysis/test_t.py").write_text(self.CRASHES)
        run = self.run_it("all")
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout.splitlines()[:2], ["pi: ran 1, skipped 0, failed 0",
                                                       "toolkit: ran 0, skipped 0, failed 1"])

    def test_the_longest_modules_start_first_and_every_module_runs_once(self):
        self.modules(aaa=self.OK, adp_ekos=self.OK, adp_mount=self.OK, zzz=self.OK)
        run = self.run_it("pi", "1")
        logs = re.search(r"^logs: (.+)$", run.stdout, re.M)[1]
        order = [line.split(":")[1] for line in (Path(logs) / "rc").read_text().splitlines()]
        self.assertEqual(order, ["test_adp_ekos", "test_adp_mount", "test_aaa", "test_zzz"])

    def test_without_uv_it_says_so_and_runs_nothing(self):
        self.modules(ok=self.OK)
        empty = self.tmp / "empty"
        empty.mkdir()
        run = self.run_it("pi", PATH=str(empty))
        self.assertEqual((run.returncode, run.stdout), (2, ""))
        self.assertIn("error: uv is not on PATH", run.stderr)


@unittest.skipUnless(PUBLISHER.is_file(), "tools/publish is not part of the public copy")
@unittest.skipUnless(shutil.which("git"), "needs git")
class MakePublicTests(ScriptCase):
    """The publisher, copied into a throwaway git repo with harmless files."""

    PNG = b"\x89PNG\r\n\x1a\n\xff\xfe"

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.write("tools/publish/readme-banner.md", b"banner\n")
        self.write("tools/publish/overlay/LICENSE", b"licence\n")
        self.write("README.md", b"# Title\n\ntext\n")
        shutil.copy2(PUBLISHER, self.repo / "tools" / "publish")
        self.git("init", "-q")
        self.git("add", "-A")

    def write(self, rel, data):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, env=self.env())

    def publish(self):
        out = self.tmp / "out"
        run = subprocess.run([sys.executable, "-B", str(self.repo / "tools/publish/make_public.py"),
                              str(out), "--allow-dirty"], capture_output=True, text=True, timeout=60,
                             env=self.env())
        files = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()}
        return run.returncode, json.loads(run.stdout), files

    def test_untracked_files_are_never_published(self):
        self.write("notes.txt", b"scratch\n")
        self.write("tools/publish/overlay/draft.txt", b"scratch\n")
        code, report, files = self.publish()
        self.assertEqual((code, report["unlisted_binaries"]), (0, []))
        self.assertEqual(files, {"README.md", "LICENSE"})

    def test_a_binary_outside_the_allowlist_fails_and_is_not_copied(self):
        self.write("docs/shot.png", self.PNG)
        self.write("pi/app/apple-touch-icon.png", self.PNG)      # on the allowlist
        self.git("add", "-A")
        code, report, files = self.publish()
        self.assertEqual((code, report["unlisted_binaries"]), (1, ["docs/shot.png"]))
        self.assertEqual(files, {"README.md", "LICENSE", "pi/app/apple-touch-icon.png"})

    def scan(self, folder):
        run = subprocess.run([sys.executable, "-B", str(self.repo / "tools/publish/make_public.py"),
                              "--scan", str(folder)], capture_output=True, text=True, timeout=60,
                             env=self.env())
        return run.returncode, run.stdout

    def test_scan_names_the_kind_and_file_but_never_the_value(self):
        value = "someone@" + "gmail.com"            # split, so this file itself passes the scan
        self.write("published/docs/a.md", f"mail {value} and {value}\n".encode())
        self.write("published/.git/config", value.encode())
        self.write("published/ok.md", b"nothing\n")
        self.assertEqual(self.scan(self.repo / "published"), (1, "docs/a.md: email (2)\n"))

    def test_scan_of_a_clean_or_missing_folder(self):
        self.write("published/ok.md", b"nothing\n")
        self.assertEqual(self.scan(self.repo / "published"), (0, "clean\n"))
        self.assertEqual(self.scan(self.repo / "nowhere"), (2, ""))

    def test_the_allowlist_names_files_that_exist(self):
        spec = importlib.util.spec_from_file_location("make_public_under_test", PUBLISHER)
        module = importlib.util.module_from_spec(spec)
        saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = saved
        self.assertEqual([rel for rel in sorted(module.BINARIES) if not (ROOT / rel).is_file()], [])


class MacSyncTests(ScriptCase):
    """mac/dragon-sync.sh: ssh asks for a terminal only when there is one (bash 3.2, set -u)."""

    def setUp(self):
        super().setUp()
        self.log = self.tmp / "ssh.ndjson"
        self.stub("ssh", f"#!{sys.executable}\nimport json, sys\n"
                         f"open({str(self.log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        self.stub("rsync", "#!/bin/sh\nexit 0\n")

    def push(self, stdin):
        run = subprocess.run([BASH, str(ROOT / "mac" / "dragon-sync.sh"), "--keep", "a b"], stdin=stdin,
                             capture_output=True, text=True, timeout=60, env=self.env(ADP_HOST="pi.test"))
        self.assertEqual(run.returncode, 0, run.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(calls), 3)
        for call in calls:
            self.assertEqual(call[:3], ["-o", "BatchMode=yes", "astronaut@pi.test"])
        for call in calls[:2]:
            self.assertEqual(len(call), 4)
        self.assertIn("dragon-sync --from ~/astrodragonpi-toolkit/incoming/analysis  --keep a\\ b;",
                      calls[2][-1])
        return calls[2][3:-1]

    def test_no_terminal_is_requested_without_one(self):
        self.assertEqual(self.push(subprocess.DEVNULL), [])

    def test_a_terminal_is_requested_when_there_is_one(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.assertEqual(self.push(slave), ["-t"])


class PiSyncCheckTests(ScriptCase):
    """pi/dragon-sync --check compares whole paths and leaves no temporary file."""

    def setUp(self):
        super().setUp()
        root = self.tmp / "astrodragonpi-toolkit"
        self.incoming = root / "incoming" / "analysis"
        self.version = root / "versions" / "20260101T000000Z"
        self.incoming.mkdir(parents=True)
        self.version.mkdir(parents=True)
        (root / "current").symlink_to("versions/20260101T000000Z")
        self.stub("flock", "#!/bin/sh\nexit 0\n")
        # the file hashes to its own text, so a manifest can be written by hand
        self.stub("sha256sum", '#!/bin/sh\nfor f in "$@"; do printf "%s  %s\\n" "$(cat "$f")" "$f"; done\n')
        self.scratch = self.tmp / "scratch"
        self.scratch.mkdir()

    def check(self, installed, pushed):
        (self.version / "MANIFEST.sha256").write_text(
            "".join(f"{digest}  ./{name}\n" for name, digest in installed.items()))
        for name, digest in pushed.items():
            (self.incoming / name).write_text(digest)
        run = subprocess.run([BASH, str(ROOT / "pi" / "dragon-sync"), "--check"], capture_output=True,
                             text=True, timeout=60, env=self.env(TMPDIR=self.scratch))
        self.assertEqual(list(self.scratch.iterdir()), [])
        return run.returncode, run.stdout

    def test_a_name_inside_another_name_is_not_a_match(self):
        self.assertEqual(self.check({"a.py.py": "h1"}, {"a.py": "h2", "a.py.py": "h1"}),
                         (10, "differs: 0 changed, 1 added, 0 removed: added a.py\n"))

    def test_a_removed_module_is_not_hidden_by_a_longer_name(self):
        self.assertEqual(self.check({"a.py": "h2", "a.py.py": "h1"}, {"a.py.py": "h1"}),
                         (10, "differs: 0 changed, 0 added, 1 removed: removed a.py\n"))

    def test_names_with_pattern_characters(self):
        names = {"a[1].py": "h1", "b+.py": "h2", "c$.py": "h3"}
        self.assertEqual(self.check(names, names), (0, "same\n"))
        self.assertEqual(self.check(names, {**names, "b+.py": "h9"}),
                         (10, "differs: 1 changed, 0 added, 0 removed: changed b+.py\n"))

    def test_no_installed_toolkit_is_exit_11(self):
        (self.version.parent.parent / "current").unlink()
        self.assertEqual(self.check({}, {"a.py": "h1"}), (11, "no Pi toolkit yet\n"))


class SelftestListTests(ScriptCase):
    """pi/toolkit_selftest.py names every polar-watch function the Pi uses, as the contract does."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("toolkit_selftest_under_test",
                                                      ROOT / "pi" / "toolkit_selftest.py")
        self.selftest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.selftest)

    def test_the_list_covers_what_the_slew_tool_uses_and_the_contract_names_it(self):
        source = (ROOT / "pi" / "align_slew.py").read_text(encoding="utf-8")
        used = set(re.findall(r"\bpw\.([A-Za-z_]\w*)", source))
        self.assertIn("latest_reading", used)
        self.assertEqual(used - set(self.selftest.PW_ATTRS), set())
        contract = (ROOT / "TOOLKIT_CONTRACT.md").read_text(encoding="utf-8")
        for name in self.selftest.TP_ATTRS + self.selftest.PW_ATTRS:
            self.assertIn(name, contract)

    def test_a_toolkit_without_latest_reading_fails_with_its_name(self):
        for module, names in (("tracking_platesolve", self.selftest.TP_ATTRS),
                              ("tracking_polarwatch", self.selftest.PW_ATTRS)):
            (self.tmp / f"{module}.py").write_text(
                "".join(f"{name} = None\n" for name in names if name != "latest_reading"))
        run = subprocess.run([sys.executable, "-B", str(ROOT / "pi" / "toolkit_selftest.py")],
                             capture_output=True, text=True, timeout=60,
                             env=self.env(ADP_ANALYSIS=self.tmp))
        self.assertEqual((run.returncode, run.stderr),
                         (1, "FAIL: tracking_polarwatch missing attribute: latest_reading\n"))


if __name__ == "__main__":
    unittest.main()
