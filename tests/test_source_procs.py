# -*- coding: utf-8 -*-
"""プロセスの木の読み手（R144-M3-S1a・正本= docs/session-identity.md の 3 節）。

  read_tree（ps を 1 回・PS_ARGV／PS_ENV）・unlisted_candidates（3.1.3 の ①・除外表と若さ）・candidate_shape（閉じた記号）・
  read_args（出口 B〔S4〕の 1 本の全文・純関数と形まで）・read_registry（<pid>.json を名前で開くだけ・*.key と一覧は開かない）・
  registry_mismatches・orphan_inbox_waits。木は tests/fixtures/live/ps.txt（実物の形・匿名化済み）。ps は起こさない（偽の run_capture）。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests" / "fixtures" / "live"
sys.path.insert(0, str(ROOT / "server"))
import office_proc  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402

NOW = 978307200.0                          # 2001-01-01T00:00:00Z＝フィクスチャの「今」
LSTART = "Mon Jan  1 00:00:00 2001"


def ps_text():
    return (LIVE / "ps.txt").read_text(encoding="utf-8")


def line(pid, ppid, tty, args, lstart="Fri Dec 29 22:31:58 2000"):
    return "%5d %5d %-8s %s     %s" % (pid, ppid, tty, lstart, args)


class TreeCase(unittest.TestCase):
    def setUp(self):
        self.tree = sp.parse_ps(ps_text())
        self.live = scb.parse_live((LIVE / "agents.json").read_text(encoding="utf-8"), at=1.0)

    def runner(self, result):
        calls = []

        def fake(argv, timeout, env, limit=None):
            calls.append((tuple(argv), timeout, dict(env), limit))
            if isinstance(result, BaseException):
                raise result
            return result
        patcher = mock.patch.object(office_proc, "run_capture", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls


class ReadTreeTest(TreeCase):
    def test_reads_ps_once_with_utc_and_c_locale(self):
        calls = self.runner((0, ps_text().encode("utf-8"), b"", ""))
        self.assertEqual(sp.read_tree(), self.tree)
        self.assertEqual(calls, [(sp.PS_ARGV, sp.TREE_TIMEOUT, sp.PS_ENV, sp.PS_MAX_BYTES)])
        self.assertEqual(sp.PS_ARGV[0], "/bin/ps")                     # 絶対パスの ps
        self.assertNotIn("HOME", sp.PS_ENV)                           # 子の環境は最小（鍵を渡さない）

    def test_failure_is_none(self):
        for result in ((1, b"", b"", ""), (None, b"", b"", "timeout"), (None, b"", b"", "no_cli"),
                       (None, b"", b"", "too_big"), RuntimeError("boom")):
            with self.subTest(result=repr(result)[:30]):
                self.runner(result)
                self.assertIsNone(sp.read_tree(0.5))

    def test_lstart_epoch_is_utc_and_locale_free(self):
        self.assertEqual(sp.lstart_epoch(LSTART), NOW)
        self.assertEqual(sp.lstart_epoch("Fri Dec 29 22:31:58 2000"), NOW - (2 * 86400 + 1 * 3600 + 28 * 60 + 2))
        for bad in ("", "x", "Mon Foo 1 00:00:00 2001", "月 11/ 2 00:00:00 2001", None, "Mon Jan 1 25:99:00 2001 x"):
            self.assertIsNone(sp.lstart_epoch(bad))


class UnlistedCandidatesTest(TreeCase):
    def test_real_tree_with_every_row_listed_has_none(self):
        self.assertEqual(sp.unlisted_candidates(self.tree, self.live.rows, NOW), ())

    def test_old_candidate_without_a_row_is_returned(self):
        target = next(r for r in self.live.rows if sp._candidate(self.tree[r.pid]))
        rows = tuple(r for r in self.live.rows if r.pid != target.pid)
        self.assertEqual(sp.unlisted_candidates(self.tree, rows, NOW), (target.pid,))

    def test_young_candidate_is_left_to_starting_unless_no_rows(self):
        tree = sp.parse_ps(ps_text() + "\n" + line(900, 104, "ttys002", "claude", "Sun Dec 31 23:59:50 2000"))
        self.assertEqual(sp.unlisted_candidates(tree, self.live.rows, NOW), ())         # 10 秒前＝起動直後の窓
        self.assertEqual(sp.unlisted_candidates(tree, self.live.rows, NOW + 6), (900,))
        everyone = sp.unlisted_candidates(tree, (), NOW)                                 # 行が 0＝候補は若さを問わず全部
        self.assertIn(900, everyone)
        self.assertEqual(set(everyone), {pid for pid, p in tree.items() if sp._candidate(p)})
        background = (scb.Row(4242, "s", "background", "", "", 0.0, "", ""),)          # interactive が 0 本でも同じ
        self.assertIn(900, sp.unlisted_candidates(tree, background, NOW))
        unreadable = sp.parse_ps(ps_text() + "\n" + line(901, 104, "ttys002", "claude", "Mon Foo  1 00:00:00 2001"))
        self.assertIn(901, sp.unlisted_candidates(unreadable, self.live.rows, NOW))     # 読めない時刻は止める側

    def test_exclusion_table(self):
        extra = [(910, "ttys020", "claude --print x"), (911, "ttys020", "claude -p x"),
                 (912, "ttys020", "/x/claude.exe --sdk-url=u"), (913, "ttys020", "claude remote-control --spawn x"),
                 (914, "ttys020", "claude --chrome-native-host"), (915, "??", "claude"),
                 (916, "ttys020", "/x/clauder"), (917, "ttys020", "zsh -c claude")]
        extra += [(920 + i, "ttys021", "claude " + sub) for i, sub in enumerate(sorted(sp.NOT_SESSION_SUBCOMMANDS))]
        keep = [(950, "ttys022", "claude --resume"), (951, "ttys022", "claude -n name --remote-control"),
                (952, "ttys022", "claude -- --print")]
        text = "\n".join(line(pid, 104, tty, args) for pid, tty, args in extra + keep)
        tree = sp.parse_ps(text)
        self.assertEqual(sp.unlisted_candidates(tree, self.live.rows, NOW), (950, 951, 952))

    def test_candidate_shape_is_a_closed_symbol(self):
        cases = {"claude --resume": "resume", "claude -r": "resume", "claude --continue": "resume", "claude -c": "resume",
                 "claude config list": "config", "claude setup-token": "setup-token", "claude": "other",
                 "claude -n secret-name": "other", "claude please fix /Users/someone/app": "other",
                 "claude -- --resume": "other"}
        for args, shape in cases.items():
            with self.subTest(args=args):
                proc = sp.parse_ps(line(5, 1, "ttys001", args))[5]
                self.assertEqual(sp.candidate_shape(proc), shape)
                self.assertIn(sp.candidate_shape(proc), sp.CANDIDATE_SHAPES)


class ReadArgsTest(TreeCase):
    def test_parse_is_pure_and_bounded(self):
        self.assertEqual(sp.parse_args_text("claude --model m --remote-control\n"),
                         ("claude", "--model", "m", "--remote-control"))
        self.assertEqual(sp.parse_args_text(b"claude -n x\n"), ("claude", "-n", "x"))
        exact = "c" * sp.ARGS_FULL_MAX
        self.assertEqual(sp.parse_args_text(exact), (exact,))
        self.assertIsNone(sp.parse_args_text("c" * (sp.ARGS_FULL_MAX + 1)))           # 4,096 字を超えたら None
        for bad in ("", "\n", "a\nb\n", None, 5):
            self.assertIsNone(sp.parse_args_text(bad))

    def test_read_args_shape(self):
        calls = self.runner((0, b"/x/claude --model m\n", b"", ""))
        self.assertEqual(sp.read_args(4242), ("/x/claude", "--model", "m"))
        self.assertEqual(calls[0][:3], (("/bin/ps", "-ww", "-o", "args=", "-p", "4242"), sp.TREE_TIMEOUT, sp.PS_ENV))
        for pid in (0, -1, "4242", True, None, 1.5):
            self.assertIsNone(sp.read_args(pid))
        self.assertEqual(len(calls), 1)                                                 # 不正な pid は ps を起こさない
        for result in ((1, b"", b"", ""), (None, b"", b"", "too_big"), RuntimeError("boom")):
            self.runner(result)
            self.assertIsNone(sp.read_args(4242))


class RegistryTest(TreeCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="registry_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.base = self.home / ".claude" / "sessions"
        self.base.mkdir(parents=True)
        self.entries = json.loads((LIVE / "registry.json").read_text(encoding="utf-8"))
        for entry in self.entries:
            (self.base / ("%d.json" % entry["pid"])).write_text(json.dumps(entry), encoding="utf-8")
            (self.base / ("%d.key" % entry["pid"])).write_text("not-for-us", encoding="utf-8")

    def test_reads_only_named_json_and_never_keys_or_listing(self):
        opened = []
        real_open = os.open

        def spy(path, *a, **kw):
            opened.append(str(path))
            return real_open(path, *a, **kw)
        pids = [e["pid"] for e in self.entries]
        with mock.patch.object(sp.os, "open", side_effect=spy), \
                mock.patch.object(sp.os, "listdir", side_effect=AssertionError("listing")), \
                mock.patch.object(sp.os, "scandir", side_effect=AssertionError("listing")):
            registry = sp.read_registry(self.home, pids + [99999, -1, "x"])
        self.assertEqual(set(registry), set(pids))
        self.assertTrue(opened)
        self.assertTrue(all(p.endswith(".json") for p in opened))
        self.assertFalse(any(p.endswith(".key") for p in opened))
        first = self.entries[0]
        self.assertEqual(registry[first["pid"]], (first["sessionId"], " ".join(first["procStart"].split())))

    def test_no_folder_means_none_and_odd_files_are_skipped(self):
        self.assertIsNone(sp.read_registry(self.home / "nowhere", [1]))
        pid = self.entries[0]["pid"]
        target = self.base / ("%d.json" % pid)
        target.unlink()
        target.symlink_to(self.base / ("%d.json" % self.entries[1]["pid"]))           # リンクは辿らない
        big = self.base / ("%d.json" % self.entries[1]["pid"])
        big.write_text(" " * (sp.REGISTRY_MAX + 1), encoding="utf-8")
        (self.base / ("%d.json" % self.entries[2]["pid"])).write_text("[1, 2]", encoding="utf-8")
        registry = sp.read_registry(self.home, [e["pid"] for e in self.entries[:3]])
        self.assertEqual(registry, {})

    def test_mismatches(self):
        registry = sp.read_registry(self.home, [e["pid"] for e in self.entries])
        self.assertEqual(sp.registry_mismatches(self.live.rows, self.tree, registry), {})
        self.assertEqual(sp.registry_mismatches(self.live.rows, self.tree, None), {})
        rows = self.live.rows
        a, b, c = rows[0].pid, rows[1].pid, rows[2].pid
        registry[a] = ("00000000-0000-4000-8000-000000000000", registry[a][1])
        registry[b] = (registry[b][0], "Mon Jan 1 00:00:00 2001")
        del registry[c]
        self.assertEqual(sp.registry_mismatches(rows, self.tree, registry), {a: "sid", b: "start", c: "missing"})
        gone = {pid: p for pid, p in self.tree.items() if pid != c}                    # 照会と ps の間に終わった＝見ない
        self.assertNotIn(c, sp.registry_mismatches(rows, gone, registry))


class OrphanTest(unittest.TestCase):
    def test_orphan_inbox_waits(self):
        text = "\n".join([
            line(10, 1, "??", "/bin/bash /fixture/hooks/office-inbox-wait.sh"),
            line(11, 1, "??", "bash -x /fixture/hooks/office-inbox-wait.sh"),
            line(12, 300, "??", "/bin/bash /fixture/hooks/office-inbox-wait.sh"),       # 親が生きている
            line(13, 1, "??", "/bin/bash /fixture/hooks/office-approval-wait.sh"),
            line(14, 1, "??", "python3 /fixture/hooks/office-inbox-wait.sh"),
        ])
        tree = sp.parse_ps(text)
        self.assertEqual(sp.orphan_inbox_waits(tree), 2)
        self.assertEqual(sp.orphan_inbox_waits(None), 0)
        self.assertEqual(sp.script_name(tree[13]), "office-approval-wait.sh")
        self.assertEqual(sp.script_name(tree[14]), "")


if __name__ == "__main__":
    unittest.main()
