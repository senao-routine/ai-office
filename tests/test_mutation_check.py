"""変異の実行と復元は一時の木で確かめる。本物の木では表の事前検査だけを行う。"""
import copy
import json
import os
from pathlib import Path
import py_compile
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from tools.mutation_check import state_directory


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/mutation_check.py"
SOURCE = b"# local\r\ndef allowed(n):\r\n    return n > 0\r\n"
EDIT = {"file": "guard.py", "old": "n > 0", "new": "n < 0"}
TEST = """\
import unittest
from guard import allowed

class GuardTest(unittest.TestCase):
    def test_guard(self):
        self.assertTrue(allowed(1))
"""


def argv(*args, **kwargs):
    return dict(argv=["{python}", *args], **kwargs)


class MutationCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.source = self.repo / "guard.py"
        self.source.write_bytes(SOURCE)
        self.source.chmod(0o751)
        (self.repo / "test_guard.py").write_text(TEST)
        self.table = self.base / "table.json"
        self.log = self.base / "result.json"
        self.row = dict(id="A", title="正の数を断る", edits=[EDIT.copy()])
        self.doc = dict(name="入力", run=[dict(unittest=["test_guard"])], mutations=[self.row])
        self.state = state_directory(self.repo)
        self.addCleanup(shutil.rmtree, self.state, True)

    def command(self, *args):
        self.table.write_text(json.dumps(self.doc))
        return [sys.executable, str(TOOL), str(self.table), "--repo", str(self.repo), *map(str, args)]

    def check(self, rc, *args, env=None):
        result = subprocess.run(self.command(*args), capture_output=True, text=True, timeout=30, env=env)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, rc, out)
        return out

    def original(self):
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o751)
        self.assertFalse(self.state.exists())

    def untouched(self, *args):
        before = self.source.stat().st_mtime_ns
        out = self.check(2, *args)
        self.assertEqual(self.source.stat().st_mtime_ns, before)
        self.original()
        return out

    def test_red_green_and_reason(self):
        self.row["expect"] = "AssertionError"
        self.check(0, "--json", self.log)
        row, = json.loads(self.log.read_bytes())
        self.assertEqual((row["id"], row["files"], row["rc"], row["red"], row["restored"]),
                         ("A", ["guard.py"], 1, True, True))
        self.assertTrue(row["run"] and row["tail"])
        self.original()
        self.row["expect"] = "別の理由"
        self.assertIn("赤だが理由が違う", self.check(1))
        self.row["edits"][0].update(old="local", new="other")
        self.assertIn("緑のまま", self.check(1))
        self.original()

    def test_preflight_all_before_write(self):
        other = copy.deepcopy(self.row)
        other["id"] = "B"
        self.doc["mutations"].append(other)
        for old, new in [("存在しない", ""), ("\r\n", ""), ("n > 0", "("), ("n > 0", "n > 0")]:
            with self.subTest(old=old, new=new):
                other["edits"][0].update(old=old, new=new)
                self.untouched("--only", "A")

    def test_preflight_finds_missing_test_names(self):
        # 名指しした試験が今の木に無ければ、回す前（事前検査）に 2 で止まり、何も書き換えない
        (self.repo / "guard.test.mjs").write_text("", encoding="utf-8")
        for run, why in (([dict(unittest=["test_missing"])], "モジュールが根の中に無い"),
                         ([dict(unittest=["test_guard.NoSuchTest"])], "クラスがファイルに無い"),
                         ([dict(unittest=["test_guard.GuardTest.test_nope"])], "メソッドがファイルに無い"),
                         ([dict(unittest=["test_guard.Guard-Test"])], "名前の形が違う"),
                         ([dict(node=["missing.test.mjs"])], "ファイルが根の中に無い"),
                         ([dict(node=["../guard.test.mjs"])], "ファイルが根の中に無い")):
            with self.subTest(run=run):
                self.doc["run"] = run
                self.assertIn(why, self.untouched("--check"))
        for run in ([dict(unittest=["test_guard"])], [dict(unittest=["test_guard.GuardTest"])],
                    [dict(unittest=["test_guard.GuardTest.test_guard"])], [dict(node=["--test-reporter=dot", "guard.test.mjs"])]):
            with self.subTest(run=run):
                self.doc["run"] = run
                self.check(0, "--check")

    def test_ordered_edits_and_multiple_files(self):
        extra = self.repo / "extra.json"
        extra.write_bytes(b'{"size":1}\r\n')
        self.row["edits"] += [dict(file="guard.py", old="n < 0", new="n < 9"),
                              dict(file="extra.json", old="1", new="2")]
        self.doc["run"] = [argv("-c", "from guard import allowed; import json,sys; "
                                 "sys.exit(7 if allowed(-1) and json.load(open('extra.json'))['size']==2 else 0)")]
        self.check(0, "--json", self.log)
        self.assertEqual(json.loads(self.log.read_bytes())[0]["rc"], 7)
        self.original()
        self.assertEqual(extra.read_bytes(), b'{"size":1}\r\n')

    def test_paths_and_private_output(self):
        outside = self.base / "outside.py"
        outside.write_bytes(SOURCE)
        (self.repo / "link.py").symlink_to(outside)
        for name in (str(outside), "../outside.py", "link.py"):
            with self.subTest(name=name):
                self.row["edits"][0]["file"] = name
                self.untouched()
                self.assertEqual(outside.read_bytes(), SOURCE)
        self.row["edits"][0]["file"] = "guard.py"
        path = self.repo / "out.json"
        self.assertIn("公開の門", self.untouched("--json", path))
        self.assertFalse(path.exists())
        self.log.symlink_to(path)
        self.untouched("--json", self.log)
        self.assertFalse(path.exists())

    def test_closed_schema_and_multiple_tables(self):
        for obj in (self.doc, self.row, self.row["edits"][0], self.doc["run"][0]):
            obj["typo"] = 1
            self.untouched()
            del obj["typo"]
        other = self.base / "other.json"
        other.write_text(json.dumps(self.doc))
        self.assertIn("重複", self.untouched(other))
        self.row["id"] = "B"
        self.check(0, other, "--only", "B", "--json", self.log)
        self.assertEqual([r["id"] for r in json.loads(self.log.read_bytes())], ["B"])

    def test_baselines_and_priority(self):
        marker = self.repo / "ran"
        self.doc["run"] = [argv("-c", "from pathlib import Path; Path('ran').touch()")]
        before = self.source.stat().st_mtime_ns
        self.check(0, "--check")
        self.assertFalse(marker.exists())
        self.assertEqual(self.source.stat().st_mtime_ns, before)
        self.doc["run"] = [argv("-c", "raise SystemExit(3)")]
        self.untouched()
        self.assertIn("復元後", self.check(2, "--no-baseline"))
        self.original()
        # 変異で取り逃し、次に元の木の検査も落ちる場合は 2 を優先する。
        self.doc["run"] = [argv("-c", "from pathlib import Path; import sys; p=Path('count'); "
                                "n=int(p.read_text()) if p.exists() else 0; p.write_text(str(n+1)); sys.exit(n==2)")]
        self.assertIn("緑のまま", self.check(2))
        self.original()

    def test_cache_and_same_size_mutations(self):
        # 元の .pyc は時計も大きさも同じなら通用する。全ての回で別の空の控えを使う。
        probe = self.repo / "probe.py"
        probe.write_text(textwrap.dedent("""
            import json, os
            from pathlib import Path
            cache = Path(os.environ["PYTHONPYCACHEPREFIX"])
            assert cache.is_dir() and not list(cache.iterdir())
            assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"
            assert (os.environ["NO_COLOR"], os.environ["FORCE_COLOR"]) == ("1", "0")
            with open("runs", "a") as out:
                out.write(json.dumps([str(cache), os.environ["HOME"], os.environ["OFFICE_HOME"]]) + "\\n")
            os.utime("guard.py", (1700000000, 1700000000))
            from guard import allowed
            raise SystemExit(not allowed(1))
        """))
        os.utime(self.source, (1700000000, 1700000000))
        cache = self.repo / "__pycache__"
        cache.mkdir()
        py_compile.compile(str(self.source), str(cache / f"guard.{sys.implementation.cache_tag}.pyc"),
                           doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        self.doc["run"] = [argv(str(probe))]
        second = copy.deepcopy(self.row)
        second.update(id="B", title="ゼロだけ通す")
        second["edits"][0]["new"] = "n ==0"
        self.doc["mutations"].append(second)
        self.check(0, "--json", self.log)
        rows = json.loads(self.log.read_bytes())
        self.assertEqual([row["red"] for row in rows], [True, True])
        samples = [json.loads(s) for s in (self.repo / "runs").read_text().splitlines()]
        self.assertEqual(len(samples), 4)
        self.assertEqual(len(set(s[0] for s in samples)), 4)
        for cache, home, office in samples:
            self.assertEqual(home, office)
            for tmp in (cache, home):
                self.assertFalse(Path(tmp).is_relative_to(self.repo))
                self.assertFalse(Path(tmp).exists())
        self.original()

    def test_venv_real_home_and_run_sequence(self):
        home = str(self.base / "real")
        env = dict(os.environ, HOME=home)
        env.pop("VENV_PY", None)
        self.doc["run"] = [dict(argv=["{venv_py}", "-c",
                              "import os, sys; assert os.environ['HOME']==sys.argv[1]!=os.environ['OFFICE_HOME']",
                              home], home="real"), dict(unittest=["test_guard"])]
        self.check(2, "--check", env=env)
        (self.repo / "verify.local").write_text('VENV_PY="' + sys.executable + '"\n')
        self.check(0, "--json", self.log, env=env)
        self.assertEqual([step["rc"] for step in json.loads(self.log.read_bytes())[0]["run"]], [0, 1])
        self.check(2, "--check", env=dict(env, VENV_PY="/absent/python"))

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_node_runner(self):
        (self.repo / "guard.test.mjs").write_text(
            "import {readFileSync} from 'node:fs';\n"
            "import assert from 'node:assert/strict';\n"
            "assert.match(readFileSync('guard.py', 'utf8'), /return n > 0/);\n")
        self.row["run"] = [dict(node=["guard.test.mjs"])]
        self.row["expect"] = "AssertionError"
        self.check(0)
        self.original()

    def test_syntax_checks(self):
        for suffix, content, old, new in [(".json", '{"x":1}', "1", "]"), (".sh", "echo ok", "ok", "'"),
                                          (".mjs", "let x = 1", "1", "("), (".js", "let x = 1", "1", "(")]:
            if suffix in (".js", ".mjs") and not shutil.which("node"):
                continue
            with self.subTest(suffix=suffix):
                path = self.repo / ("other" + suffix)
                path.write_text(content)
                self.row["edits"] = [dict(file=path.name, old=old, new=new)]
                self.untouched("--check")
                self.assertEqual(path.read_text(), content)

    def worker(self, mode):
        script = self.repo / "worker.py"
        script.write_text(textwrap.dedent("""
            import os, signal, subprocess, sys, time
            from pathlib import Path
            from guard import allowed
            if allowed(1):
                sys.exit(0)
            code = "import time; time.sleep(30)"
            if sys.argv[1] == "timeout":
                code = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); " + code
            child = subprocess.Popen([sys.executable, "-c", code])
            Path("pids").write_text("%d %d" % (os.getpid(), child.pid))
            if sys.argv[1] == "crash":
                Path("guard.py").write_bytes(b"# interrupted")
                os.kill(os.getpid(), signal.SIGKILL)
            time.sleep(30)
        """))
        self.doc["run"] = [argv(script.name, mode)]

    def pids(self):
        path = self.repo / "pids"
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if path.exists() and len(path.read_text().split()) == 2:
                return list(map(int, path.read_text().split()))
            time.sleep(0.02)
        self.fail("試験の子が起動しなかった")

    def gone(self, pids):
        for pid in pids:
            end = time.monotonic() + 5
            while time.monotonic() < end:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail(f"子が残っている: {pid}")

    def test_timeout_and_child_crash(self):
        for mode, rc, verdict in [("timeout", 1, "時間切れ"), ("crash", 0, "✓ 赤")]:
            with self.subTest(mode=mode):
                self.worker(mode)
                self.assertIn(verdict, self.check(rc, "--timeout", "2"))
                self.gone(self.pids())
                self.original()

    def test_interrupt_and_lock(self):
        self.worker("wait")
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=sig):
                (self.repo / "pids").unlink(missing_ok=True)
                with subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as p:
                    try:
                        pids = self.pids()
                        self.assertIn("ロック", self.check(2, "--check"))
                        p.send_signal(sig)
                        out, _ = p.communicate(timeout=12)
                        self.assertEqual(p.returncode, 2, out)
                    finally:
                        p.terminate()
                self.gone(pids)
                self.original()

    def test_crash_recovery(self):
        for mode in ("変異のまま", "元のまま", "別の編集"):
            with self.subTest(mode=mode):
                self.worker("wait")
                pidfile = self.repo / "pids"
                pidfile.unlink(missing_ok=True)
                with subprocess.Popen(self.command(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as p:
                    try:
                        pids = self.pids()
                        p.kill()
                        p.wait(5)
                    finally:
                        p.terminate()
                        if pidfile.exists():
                            os.killpg(self.pids()[0], signal.SIGTERM)
                self.gone(pids)
                if mode == "変異のまま":
                    self.assertNotEqual(self.source.read_bytes(), SOURCE)
                    self.assertIn("控えから復元", self.check(0, "--check"))
                elif mode == "元のまま":
                    self.source.write_bytes(SOURCE)
                    before = self.source.stat().st_mtime_ns
                    self.check(0, "--check")
                    self.assertEqual(self.source.stat().st_mtime_ns, before)
                else:
                    self.source.write_bytes(b"# changed")
                    out = self.check(2, "--check")
                    for label in ("元", "変異", "現在"):
                        self.assertRegex(out, label + "=[0-9a-f]{64}")
                    self.assertEqual(self.source.read_bytes(), b"# changed")
                    self.assertTrue((self.state / "backup.json").is_file())
                    self.source.write_bytes(SOURCE)
                    self.check(0, "--check")
                self.original()


class RealTablesTest(unittest.TestCase):
    def test_all_tables_apply(self):
        tables = sorted((ROOT / "tests" / "mutations").glob("*.json"))
        self.assertTrue(tables)
        res = subprocess.run([sys.executable, str(TOOL), "--check", *map(str, tables)], cwd=ROOT,
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
