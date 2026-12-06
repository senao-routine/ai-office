# -*- coding: utf-8 -*-
"""R144-M3-S2a 新しく始める: POST /api/term/open が組む argv・不正な入力・Codex だけのプロジェクト・置き場の分岐・Origin・監査 term_open。
計画= ~/.claude/plans/r144-m3-v2.md の S2a・正本の 4 節 #8・#11・#22。端末は起こさない（office_pty.open_term を差し替える）・
一時の HOME と偽の CLI だけ（tests/_term_home.py）。"""
import json
import pathlib
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _term_home import TermHome, handler_call  # noqa: E402

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TOOLS = json.loads((pathlib.Path(__file__).resolve().parent.parent / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))
TABLE = {t["id"]: t for t in TOOLS}


class TermOpenBase(unittest.TestCase):
    def setUp(self):
        self.h = TermHome()
        self.s = self.h.office
        self.cwd = self.h.folder("proj-claude")
        self.pid = self.s.project_id_for(self.cwd)
        self.patch(self.s.projects_index, "projects_json",
                   return_value={"projects": [{"cwd": self.cwd, "name": "proj-claude", "lastActive": 200.0}]})
        self.patch(self.s, "office_json", return_value={"roster": []})
        self.gates = []
        self.patch(self.s, "_flag_gate_arm", side_effect=lambda gate, term_id: self.gates.append(gate))
        self.launched = []
        self.patch(self.s.office_pty, "open_term", side_effect=self.fake_open)

    def tearDown(self):
        mock.patch.stopall()
        self.h.close()

    def patch(self, obj, name, **kw):
        return mock.patch.object(obj, name, **kw).start()

    def fake_open(self, argv, cwd=None, env=None, cols=100, rows=30, kind="", session=None, project_id=None, linked=False):
        self.launched.append({"argv": list(argv), "cwd": cwd, "env": dict(env or {}), "kind": kind,
                              "session": session, "project_id": project_id, "linked": linked})
        term = mock.Mock()
        term.public.return_value = {"id": "f" * 16, "kind": kind, "session": session, "projectId": project_id,
                                    "alive": True}
        return term, ""

    def post(self, **body):
        code, raw = handler_call(self.s, "POST", "/api/term/open", body)
        return code, json.loads(raw)


class TermArgvTest(TermOpenBase):
    def test_unspecified_has_no_flags(self):
        """指定しなければ旗を付けない＝いつも打つ claude・codex と同じ（会話の id だけ確定で持つ）。"""
        code, out = self.post(kind="claude", projectId=self.pid, cols=90, rows=20)
        self.assertEqual((code, out["ok"], out["place"]), (200, True, "pty"), out)
        argv = self.launched[-1]["argv"]
        self.assertEqual(argv[:2], [self.h.cli["claude"], "--session-id"])
        self.assertEqual(len(argv), 3, argv)
        self.assertRegex(argv[2], UUID)
        self.assertEqual(self.launched[-1]["session"], argv[2], "端末とセッションの対応を確定で持っていない")
        self.assertEqual(self.launched[-1]["cwd"], self.cwd)
        code, _out = self.post(kind="codex", projectId=self.pid)
        self.assertEqual(code, 200)
        self.assertEqual(self.launched[-1]["argv"], [self.h.cli["codex"]])
        self.assertIsNone(self.launched[-1]["session"])
        code, _out = self.post(kind="shell")
        self.assertEqual((code, self.launched[-1]["argv"]), (200, ["/bin/sh", "-il"]))
        self.assertEqual(self.gates, [], "指定なしの起動で旗の門を仕掛けた")
        # R144-M3-S1c: 一覧の pid の行で会話を結ぶのは Claude の端末だけ（Codex は書き手の印＝S2b-1・シェルは会話を持たない）
        self.assertEqual([(x["kind"], x["linked"]) for x in self.launched], [("claude", True), ("codex", False), ("shell", False)])

    def test_table_values_become_flags(self):
        """表に在る組だけが旗になる（Claude は --model／--effort・Codex は -m／-c model_reasoning_effort=）。"""
        for tool, model_flag in (("claude", "--model"), ("codex", "-m")):
            for model in TABLE[tool]["models"]:
                for effort in model["efforts"]:
                    code, out = self.post(kind=tool, projectId=self.pid, model=model["id"], effort=effort)
                    self.assertEqual(code, 200, (tool, model["id"], effort, out))
                    argv = self.launched[-1]["argv"]
                    tail = argv[3:] if tool == "claude" else argv[1:]
                    want = ([model_flag, model["id"], "--effort", effort] if tool == "claude"
                            else [model_flag, model["id"], "-c", "model_reasoning_effort=" + effort])
                    self.assertEqual(tail, want, argv)
        code, _ = self.post(kind="claude", projectId=self.pid, model=TABLE["claude"]["models"][0]["id"])
        self.assertEqual(self.launched[-1]["argv"][3:], ["--model", TABLE["claude"]["models"][0]["id"]])
        code, _ = self.post(kind="codex", projectId=self.pid, effort="low")
        self.assertEqual(self.launched[-1]["argv"], [self.h.cli["codex"], "-c", "model_reasoning_effort=low"])
        self.assertGreater(len(self.gates), 10, "旗つきの起動で旗の門を仕掛けない")

    def test_phone_and_name_become_allowed_flags(self):
        """「スマホから触る」と名前は、サーバーが --remote-control・-n <名前> に組む（旗の文字列そのものは受けない）。"""
        code, out = self.post(kind="claude", projectId=self.pid, remoteControl=True, name="夜の 作業 (2)")
        self.assertEqual(code, 200, out)
        self.assertEqual(self.launched[-1]["argv"][3:], ["--remote-control", "-n", "夜の 作業 (2)"])
        code, out = self.post(kind="claude", projectId=self.pid, remoteControl=False, name="")
        self.assertEqual(len(self.launched[-1]["argv"]), 3, "偽・空の値で旗を付けた")
        code, out = self.post(kind="claude", projectId=self.pid, flags=["--dangerously-skip-permissions"],
                              extraFlags=["--add-dir", "/"], argv=["/usr/bin/touch", "/tmp/x"], cmd="x")
        self.assertEqual(code, 200, "読まない鍵で断った（今までどおり読まずに起こす）")
        self.assertEqual(len(self.launched[-1]["argv"]), 3, "本文の旗の文字列が argv に入った")

    def test_invalid_inputs_never_launch(self):
        claude, codex = TABLE["claude"], TABLE["codex"]
        lightest = codex["models"][-1]
        cases = [
            ({"kind": "rm -rf /"}, 400, "bad_kind"),
            ({"kind": None}, 400, "bad_kind"),
            ({"kind": "claude", "model": "no-such-model"}, 400, "bad_model"),
            ({"kind": "claude", "model": codex["models"][0]["id"]}, 400, "bad_model"),          # 別の道具のモデル
            ({"kind": "claude", "model": ["--help"]}, 400, "bad_model"),
            ({"kind": "claude", "model": "--help"}, 400, "bad_model"),
            ({"kind": "codex", "model": lightest["id"], "effort": "ultra"}, 400, "bad_effort"),  # 最軽量の行は ultra を持たない
            ({"kind": "claude", "effort": "ultra"}, 400, "bad_effort"),                          # Claude の列に無い
            ({"kind": "claude", "effort": "high --help"}, 400, "bad_effort"),
            ({"kind": "claude", "effort": 3}, 400, "bad_effort"),
            ({"kind": "shell", "model": claude["models"][0]["id"]}, 400, "bad_model"),
            ({"kind": "claude", "resume": "01234567-89ab-4def-8123-456789abcdef"}, 400, "bad_resume"),
            ({"kind": "claude", "replaceTerm": "abc"}, 400, "bad_resume"),
            ({"kind": "claude", "place": ""}, 400, "bad_place"),
            ({"kind": "claude", "place": None}, 400, "bad_place"),                               # 【11】null は鍵の欠落と別
            ({"kind": "claude", "place": "nowhere"}, 400, "bad_place"),
            ({"kind": "claude", "place": ["pty"]}, 400, "bad_place"),
            ({"kind": "claude", "place": "app"}, 409, "place_unavailable"),
            ({"kind": "claude", "place": "borrow"}, 409, "place_unavailable"),
            ({"kind": "shell", "place": "app"}, 409, "place_unavailable"),
            ({"kind": "claude", "remoteControl": "yes"}, 400, "bad_flag"),
            ({"kind": "claude", "remoteControl": 1}, 400, "bad_flag"),
            ({"kind": "claude", "name": 7}, 400, "bad_flag"),
            ({"kind": "claude", "name": "-x"}, 400, "bad_flag"),
            ({"kind": "claude", "name": "a\nb"}, 400, "bad_flag"),
            ({"kind": "claude", "name": "x" * 121}, 400, "bad_flag"),
            ({"kind": "claude", "name": "   "}, 400, "bad_flag"),
            ({"kind": "claude", "name": "a‮b"}, 400, "bad_flag"),                          # 双方向の上書き
            ({"kind": "codex", "remoteControl": True}, 400, "bad_flag"),
            ({"kind": "codex", "name": "x"}, 400, "bad_flag"),
            ({"kind": "claude"}, 404, "no_project"),                                             # プロジェクトの外では起こさない
            ({"kind": "claude", "projectId": "0" * 12}, 404, "no_project"),
        ]
        for body, code, error in cases:
            with self.subTest(body=body):
                if "projectId" not in body and error != "no_project":
                    body = {**body, "projectId": self.pid}
                got, out = self.post(**body)
                self.assertEqual((got, out.get("error")), (code, error), out)
                self.assertFalse(out["ok"])
        self.assertEqual(self.launched, [], "断った要求で端末を起こした")
        self.assertGreaterEqual(len(cases), 13)
        self.assertEqual(self.post(kind="claude", projectId=self.pid, name="x" * 120)[0], 200, "120 字の名前を断った")

    def test_broken_table_refuses_phone_and_name(self):
        """【8】表を有効に読めていない間は、スマホから触る・名前（旗の許可リストの旗）も通さない＝空の並びだけ。"""
        broken = self.h.root / "broken-tools.json"
        broken.write_text("{", encoding="utf-8")
        with mock.patch.object(self.s.office_tools, "CATALOG", broken):
            for body in ({"remoteControl": True}, {"name": "x"}):
                code, out = self.post(kind="claude", projectId=self.pid, **body)
                self.assertEqual((code, out["error"]), (400, "bad_flag"), body)
            code, out = self.post(kind="claude", projectId=self.pid)
            self.assertEqual(code, 200, "表が壊れていても指定なしは開ける")
        self.assertEqual(len(self.launched), 1)

    def test_open_requires_origin(self):
        """POST /api/term/open は Origin 必須（R142-S1-0 の _STRICT_POST の /api/term/）。"""
        code, _ = handler_call(self.s, "POST", "/api/term/open", {"kind": "claude", "projectId": self.pid},
                               headers={"Origin": None})
        self.assertEqual(code, 403)
        code, _ = handler_call(self.s, "POST", "/api/term/open", {"kind": "claude", "projectId": self.pid},
                               headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 403)
        self.assertEqual(self.launched, [])


class TermCodexOnlyTest(TermOpenBase):
    def test_codex_only_folder_starts_and_exec_only_does_not(self):
        human, exec_only = self.h.folder("proj-codex"), self.h.folder("proj-exec")
        self.h.codex_threads([
            {"cwd": human, "updated_at": 300, "thread_source": "user", "originator": "codex-tui"},
            {"cwd": exec_only, "updated_at": 400, "thread_source": "user", "originator": "codex_exec"},
        ])
        code, out = self.post(kind="codex", projectId=self.s.project_id_for(human))
        self.assertEqual(code, 200, out)
        self.assertEqual(self.launched[-1]["cwd"], human)
        code, out = self.post(kind="claude", projectId=self.s.project_id_for(human))
        self.assertEqual(code, 200, "人が使った Codex のフォルダで Claude を始められない")
        code, out = self.post(kind="codex", projectId=self.s.project_id_for(exec_only))
        self.assertEqual((code, out["error"]), (404, "no_project"), "自動の実行だけのフォルダで起こした")


class TermPlaceTest(TermOpenBase):
    def hook(self, usable=True):
        calls = []

        def opener(project_id, argv, env, cwd):
            calls.append({"project_id": project_id, "argv": list(argv), "cwd": cwd, "env": dict(env)})
            return {"key": "fake-window"}, ""
        return {"usable": lambda: usable, "open": opener}, calls

    def test_default_is_the_app_terminal_now(self):
        self.assertEqual(self.s._term_places(), {"usable": ["pty"], "default": "pty"})
        for body in ({}, {"place": "pty"}):
            code, out = self.post(kind="claude", projectId=self.pid, **body)
            self.assertEqual((code, out["place"]), (200, "pty"))

    def test_app_and_borrow_receive_the_same_argv(self):
        """型 A（app）・間借り（borrow）の起こし口には、同じ term_spec の argv がそのまま渡る（偽の口で確かめる・R142 がつなぐ）。"""
        model = TABLE["claude"]["models"][0]["id"]
        self.post(kind="claude", projectId=self.pid, model=model, effort="low")
        pty_argv = self.launched[-1]["argv"]
        app, app_calls = self.hook()
        borrow, borrow_calls = self.hook()
        with mock.patch.dict(self.s._PLACE_OPENERS, {"app": app, "borrow": borrow}):
            self.assertEqual(self.s._term_places(), {"usable": ["app", "borrow", "pty"], "default": "app"})
            code, out = self.post(kind="claude", projectId=self.pid, model=model, effort="low")   # 省略＝使える中の既定＝型 A
            self.assertEqual((code, out["place"], out["window"]), (200, "app", {"key": "fake-window"}), out)
            code, out = self.post(kind="claude", projectId=self.pid, model=model, effort="low", place="borrow")
            self.assertEqual((code, out["place"]), (200, "borrow"))
            code, out = self.post(kind="claude", projectId=self.pid, model=model, effort="low", place="pty")
            self.assertEqual((code, out["place"]), (200, "pty"))
        for calls in (app_calls, borrow_calls):
            self.assertEqual(len(calls), 1)
            got = calls[0]["argv"]
            self.assertEqual([got[0], got[1]] + got[3:], [pty_argv[0], pty_argv[1]] + pty_argv[3:], "置き場で argv が変わった")
            self.assertRegex(got[2], UUID)
            self.assertEqual(calls[0]["cwd"], self.cwd)
        self.assertEqual(len(self.launched), 2, "型 A・間借りを選んだのにアプリの端末も起こした")

    def test_unusable_place_is_refused_not_replaced(self):
        """使えない置き場は place_unavailable で断り、黙って別の置き場（アプリの端末）で起こさない。"""
        app, calls = self.hook(usable=False)
        with mock.patch.dict(self.s._PLACE_OPENERS, {"app": app}):
            self.assertEqual(self.s._term_places()["default"], "pty", "使えない型 A を既定にした")
            code, out = self.post(kind="claude", projectId=self.pid, place="app")
            self.assertEqual((code, out["error"]), (409, "place_unavailable"))
        self.assertEqual((self.launched, calls), ([], []))

    def test_broken_hook_fails_closed(self):
        def broken(*_a):
            raise RuntimeError("boom")
        with mock.patch.dict(self.s._PLACE_OPENERS, {"app": {"usable": lambda: True, "open": broken}}):
            code, out = self.post(kind="claude", projectId=self.pid)
            self.assertEqual((code, out["error"]), (500, "spawn_failed"))
        with mock.patch.dict(self.s._PLACE_OPENERS, {"app": {"usable": broken, "open": broken}}):
            self.assertEqual(self.s._term_places()["usable"], ["pty"], "照会の失敗を使えると読んだ")


class TermAuditTest(TermOpenBase):
    def test_audit_has_place_and_no_body(self):
        """監査 term_open: 道具・指定の有無・置き場（3 語のどれか）・結果コード・所要だけ（本文・パス・名前・モデルの値は書かない）。"""
        model = TABLE["claude"]["models"][0]["id"]
        self.post(kind="claude", projectId=self.pid, model=model, effort="high", remoteControl=True, name="ひみつの名前")
        self.post(kind="codex", projectId=self.pid)
        self.post(kind="claude", projectId=self.pid, place="nowhere")
        self.post(kind="claude", projectId=self.pid, place="app")
        rows = self.h.audit("term_open")
        self.assertEqual(len(rows), 4, rows)
        allowed = {"kind", "ts", "tool", "model", "effort", "remoteControl", "name", "place", "result", "ms"}
        for row in rows:
            self.assertLessEqual(set(row), allowed, row)
            self.assertIn(row["tool"], ("claude", "codex", "shell", "other"))
            if "place" in row:
                self.assertIn(row["place"], ("app", "borrow", "pty"))
        self.assertEqual([r["result"] for r in rows], ["ok", "ok", "bad_place", "place_unavailable"])
        self.assertEqual([r.get("place") for r in rows], ["pty", "pty", None, "app"])
        first = rows[0]
        self.assertEqual((first["model"], first["effort"], first["remoteControl"], first["name"]), (True, True, True, True))
        self.assertEqual((rows[1]["model"], rows[1]["name"]), (False, False))
        text = (self.h.home / ".claude" / "office_actions_audit.jsonl").read_text(encoding="utf-8")
        for secret in ("ひみつ", model, self.cwd, "proj-claude", self.pid):
            self.assertNotIn(secret, text, f"監査に {secret!r} が出た")


if __name__ == "__main__":
    unittest.main()
