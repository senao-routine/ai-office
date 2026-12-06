# -*- coding: utf-8 -*-
"""R144-M3-S2a 新しく始める先の候補（GET /api/term/targets・ローカル専用・パスを返さない・office_json に載せない）。
Claude の記録＋人が使った Codex の会話の cwd（originator が TUI・Desktop かつ thread_source が user）を、同じフォルダで畳み、
新しい順に 24 件まで。worktree の根・一時の置き場・実在しないフォルダと、自動の実行（exec）・サブエージェントだけのフォルダは出さない。
使える置き場の一覧と既定・道具ごとの旗の門の札を添える。一時の HOME と偽の CLI だけ（tests/_term_home.py）。"""
import json
import os
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _term_home import TermHome, handler_call  # noqa: E402


class TermTargetsTest(unittest.TestCase):
    def setUp(self):
        self.h = TermHome()
        self.s = self.h.office
        self.claude_rows = []
        mock.patch.object(self.s.projects_index, "projects_json",
                          side_effect=lambda *a, **k: {"projects": self.claude_rows}).start()
        mock.patch.object(self.s, "office_json", return_value={"roster": []}).start()

    def tearDown(self):
        mock.patch.stopall()
        self.h.close()

    def targets(self):
        code, raw = handler_call(self.s, "GET", "/api/term/targets")
        self.assertEqual(code, 200, raw)
        return json.loads(raw), raw.decode("utf-8")

    def test_candidates_merge_and_filter(self):
        both, claude_only, codex_only = self.h.folder("both"), self.h.folder("claude-only"), self.h.folder("codex-only")
        exec_only, sub_only, auto_only = self.h.folder("exec-only"), self.h.folder("sub-only"), self.h.folder("auto-only")
        worktree = self.h.folder("repo/.claude/worktrees/agent-1")
        gone = str(self.h.root / "work" / "deleted")
        scratch = str(self.h.scratch / "scratch-codex")              # 試験の「一時の置き場」の下（在るフォルダ）
        os.makedirs(scratch)
        self.claude_rows = [
            {"cwd": claude_only, "name": "claude-only", "lastActive": 500.0},
            {"cwd": both, "name": "both", "lastActive": 100.0},
            {"cwd": worktree, "name": "agent-1", "lastActive": 900.0},
            {"cwd": gone, "name": "deleted", "lastActive": 800.0},
            {"cwd": "relative/path", "name": "rel", "lastActive": 700.0},
        ]
        self.h.codex_threads([
            {"cwd": codex_only, "updated_at": 600, "thread_source": "user", "originator": "Codex Desktop"},
            {"cwd": codex_only, "updated_at": 300, "thread_source": "user", "originator": "codex-tui"},
            {"cwd": both, "updated_at": 400, "thread_source": "user", "originator": "codex_work_desktop"},
            {"cwd": exec_only, "updated_at": 990, "thread_source": "user", "originator": "codex_exec"},
            {"cwd": sub_only, "updated_at": 980, "thread_source": "subagent", "originator": "codex-tui"},
            {"cwd": auto_only, "updated_at": 970, "thread_source": "automation", "originator": "codex-tui"},
            {"cwd": scratch, "updated_at": 960, "thread_source": "user", "originator": "codex-tui"},
            {"cwd": worktree, "updated_at": 950, "thread_source": "user", "originator": "codex-tui"},
            {"cwd": gone, "updated_at": 940, "thread_source": "user", "originator": "codex-tui"},
        ])
        out, raw = self.targets()
        got = [(t["name"], t["claude"], t["codex"]) for t in out["targets"]]
        self.assertEqual(got, [("codex-only", False, True), ("claude-only", True, False), ("both", True, True)],
                         "候補の絞り・畳み・新しい順が違う")
        pid = {self.s.project_id_for(p): p for p in (both, claude_only, codex_only)}
        self.assertEqual({t["projectId"] for t in out["targets"]}, set(pid))
        for t in out["targets"]:
            self.assertEqual(set(t), {"projectId", "name", "claude", "codex"}, "候補に知らない鍵（パスなど）を載せた")
        for path in (str(self.h.root), both, codex_only, scratch, "worktrees"):
            self.assertNotIn(path, raw, f"候補の応答にパスが出た: {path}")
        self.assertEqual(out["places"], {"usable": ["pty"], "default": "pty"})
        self.assertEqual(out["gate"], {"claude": {"state": "open"}, "codex": {"state": "open"}})

    def test_cap_and_order(self):
        self.claude_rows = [{"cwd": self.h.folder(f"c{i:02d}"), "name": f"c{i:02d}", "lastActive": float(i)} for i in range(30)]
        out, _ = self.targets()
        names = [t["name"] for t in out["targets"]]
        self.assertEqual(len(names), 24)
        self.assertEqual(names, [f"c{i:02d}" for i in range(29, 5, -1)], "新しい順に 24 件まで")

    def test_old_schema_offers_no_codex_only_folder(self):
        """人の利用と自動の実行を見分けられない表（thread_source・originator の列が無い版）は候補にしない。"""
        folder = self.h.folder("old")
        self.h.codex_threads([{"cwd": folder, "updated_at": 1}],
                             columns=("id TEXT PRIMARY KEY", "updated_at INTEGER", "cwd TEXT", "source TEXT"))
        self.assertEqual(self.targets()[0]["targets"], [])
        self.assertEqual(self.s.source_codex.local_projects(self.h.home, self.s.project_id_for), [])

    def test_gate_view_and_missing_cli(self):
        with mock.patch.dict(os.environ, {"OFFICE_CODEX_BIN": str(self.h.root / "no-such-codex")}):
            out, _ = self.targets()
        self.assertEqual(out["gate"]["codex"], {"state": "none"})
        self.assertEqual(out["gate"]["claude"], {"state": "open"})

    def test_route_is_local_and_csrf_guarded(self):
        code, _ = handler_call(self.s, "GET", "/api/term/targets", headers={"X-Office-Local": None})
        self.assertEqual(code, 403)
        code, _ = handler_call(self.s, "GET", "/api/term/targets", client="192.168.1.20")
        self.assertEqual(code, 403)
        code, _ = handler_call(self.s, "GET", "/api/term/targets", headers={"Origin": None})
        self.assertEqual(code, 200, "同じオリジンの GET（Origin なし）が通らない")

    def test_scratch_folder(self):
        sf = self.s.source_codex.scratch_folder
        with mock.patch.dict(os.environ):
            os.environ.pop("OFFICE_SCRATCH_ROOTS", None)            # 本番の既定（差し替えない）
            for path in ("/tmp", "/tmp/x", "/private/tmp/a/b", "/var/folders/xy/T/p", "/private/var/folders/q",
                         "/Users/u/repo/.claude/worktrees/agent-1", "/Users/u/repo/.claude/worktrees/agent-1/sub",
                         "/Users/u/.codex/worktrees/abcd/repo", "/Users/u/repo/.worktrees/w1"):
                self.assertTrue(sf(path), path)
            for path in ("/Users/u/work/app", "/Users/u/tmpfiles/x", "/Users/u/repo/.claude/worktrees/agent-1/tests/artifacts/x/y",
                         "/Users/u/worktrees-notes/a/b/c", "/opt/tmp/x"):
                self.assertFalse(sf(path), path)
        # 試験の差し替え（OFFICE_SCRATCH_ROOTS）: 一時の置き場はその道筋の下だけ＝/tmp の下でも正常系にできる（worktree の根は今までどおり）
        with mock.patch.dict(os.environ, {"OFFICE_SCRATCH_ROOTS": "/x/scratch" + os.pathsep + "/y/tmp"}):
            self.assertTrue(sf("/x/scratch/a") and sf("/y/tmp") and sf("/Users/u/repo/.claude/worktrees/agent-1"))
            self.assertFalse(sf("/tmp/checkout/work/app") or sf("/private/var/folders/q/work/app") or sf("/x/scratched"))

    def test_candidates_survive_a_checkout_under_a_temp_root(self):
        """【9】チェックアウト（試験の作業フォルダ）が一時の置き場（/tmp・/private/var/folders）の下にあっても、正常系の候補は消えない
        （試験は一時の置き場の判定を OFFICE_SCRATCH_ROOTS で差し替える）。本番の除外の条件は緩めない。"""
        app = self.h.folder("app")
        self.claude_rows = [{"cwd": app, "name": "app", "lastActive": 1.0}]
        tmp_parent = os.path.dirname(str(self.h.root))
        with mock.patch.object(self.s.source_codex.tempfile, "gettempdir", return_value=tmp_parent):
            self.assertEqual([t["name"] for t in self.targets()[0]["targets"]], ["app"],
                             "チェックアウトが一時の置き場の下だと正常系の候補が消えた")
            with mock.patch.dict(os.environ):
                os.environ.pop("OFFICE_SCRATCH_ROOTS", None)
                self.assertEqual(self.targets()[0]["targets"], [], "本番の既定（一時の置き場の下は外す）を緩めた")

    def test_same_names_get_a_parent_word(self):
        """【7】別の場所の同じ名前のフォルダは、ぶつかった候補にだけ親フォルダの名前 1 語を添える（絶対パス・ホームからの道筋は返さない）。"""
        one, two = self.h.folder("alpha/app"), self.h.folder("beta/app")
        solo = self.h.folder("gamma/solo")
        self.claude_rows = [{"cwd": one, "name": "app", "lastActive": 3.0}, {"cwd": two, "name": "app", "lastActive": 2.0},
                            {"cwd": solo, "name": "solo", "lastActive": 1.0}]
        out, raw = self.targets()
        got = {t["name"] + "|" + t.get("hint", "") for t in out["targets"]}
        self.assertEqual(got, {"app|alpha", "app|beta", "solo|"}, "同じ名前の候補を見分けられない／ぶつからない候補にも添えた")
        for t in out["targets"]:
            self.assertLessEqual(set(t), {"projectId", "name", "claude", "codex", "hint"})
            self.assertNotIn("/", t.get("hint", ""), "見分けの語に道筋を入れた")
        self.assertNotIn(str(self.h.root), raw)
        # 親がホームそのもの（ユーザー名が出る）のときは名前を出さない
        home_app = self.h.home / "app"
        home_app.mkdir()
        self.claude_rows = [{"cwd": str(home_app), "name": "app", "lastActive": 3.0}, {"cwd": one, "name": "app", "lastActive": 2.0}]
        hints = sorted(t.get("hint", "") for t in self.targets()[0]["targets"])
        self.assertEqual(hints, ["alpha", "~"], hints)

    def test_path_shaped_names_become_the_folder_name(self):
        """【4】人が付けた表示名がパスの形（区切りを含む・~ で始まる）なら、フォルダの末尾の名前に置き換える。名前と hint の
        どちらにもパスが出ないことを固定する（置き換えた後にぶつかった名前は hint で見分ける）。"""
        a, b = self.h.folder("one/proj-a"), self.h.folder("two/proj-b")
        c, d, e = self.h.folder("three/proj-c"), self.h.folder("four/proj-d"), self.h.folder("five/proj-a")
        self.claude_rows = [
            {"cwd": a, "name": a, "lastActive": 6.0},                     # 絶対パスそのもの
            {"cwd": b, "name": "~/secret/proj-b", "lastActive": 5.0},
            {"cwd": c, "name": "team\\proj", "lastActive": 4.0},
            {"cwd": d, "name": "~", "lastActive": 3.0},
            {"cwd": e, "name": "読める名前", "lastActive": 2.0},
        ]
        out, raw = self.targets()
        self.assertEqual([t["name"] for t in out["targets"]], ["proj-a", "proj-b", "proj-c", "proj-d", "読める名前"],
                         "パスの形の表示名をそのまま返した")
        for t in out["targets"]:
            for value in (t["name"], t.get("hint", "")):
                self.assertFalse("/" in value or "\\" in value or (value.startswith("~") and value != "~"), value)
            self.assertNotEqual(t["name"], "~")
        for path in (str(self.h.root), str(self.h.home), "secret", "team"):
            self.assertNotIn(path, raw, f"候補の応答にパスの切れ端が出た: {path}")
        # 置き換えた名前が、別の候補の名前とぶつかれば hint で見分ける
        self.claude_rows = [{"cwd": a, "name": a, "lastActive": 2.0}, {"cwd": e, "name": "proj-a", "lastActive": 1.0}]
        got = sorted((t["name"], t.get("hint", "")) for t in self.targets()[0]["targets"])
        self.assertEqual(got, [("proj-a", "five"), ("proj-a", "one")])


if __name__ == "__main__":
    unittest.main()
