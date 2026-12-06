# -*- coding: utf-8 -*-
"""R144-M3-S2a 既定のモデルを書き換えないための門 (a)（静的・計画 3.5）: argv は許した旗と表の値だけ・引き継ぐ旗は
office_tools.check_flags の 1 つの許可リストの中だけ・権限の確認を飛ばす旗は付けない・指定なしは旗なし・位置引数と /model の字は入らない・
M3 の経路は既定の設定（~/.claude/settings*.json・~/.claude.json・~/.codex/config.toml）へ 1 バイトも書かない・端末へ打鍵しない・
子の環境はログインに要る USER・LOGNAME を持ち、鍵になりうる変数を持たない。一時の HOME と偽の CLI だけ（tests/_term_home.py）。"""
import builtins
import json
import os
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _term_home import TermHome, handler_call  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS = {t["id"]: t for t in json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))}
SID = "01234567-89ab-4def-8123-456789abcdef"


class FlagsAllowlistTest(unittest.TestCase):
    """office_tools.check_flags（旗の許可リスト 1 つ）と check（表の値）。office_server を読まずに見る。"""

    @classmethod
    def setUpClass(cls):
        cls.h = TermHome()
        cls.t = cls.h.office.office_tools

    @classmethod
    def tearDownClass(cls):
        cls.h.close()

    def test_allowed_flags_are_normalized(self):
        ok = {
            (): (),
            ("--remote-control",): ("--remote-control",),
            ("--remote-control", "work mac"): ("--remote-control=work mac",),
            ("--remote-control=作業",): ("--remote-control=作業",),
            ("--remote-control", "-n", "a"): ("--remote-control", "-n", "a"),
            ("-n", "夜の 作業 (2)"): ("-n", "夜の 作業 (2)"),
            ("--name", "x.y/z:1・2"): ("-n", "x.y/z:1・2"),
            ("--name=x",): ("-n", "x"),
            ("--permission-mode", "plan"): ("--permission-mode", "plan"),
            ("--permission-mode=auto",): ("--permission-mode", "auto"),
        }
        for flags, want in ok.items():
            with self.subTest(flags=flags):
                self.assertEqual(self.t.check_flags("claude", list(flags)), (want, ""))
        for mode in TOOLS["claude"]["permissionModes"]:
            self.assertEqual(self.t.check_flags("claude", ["--permission-mode", mode])[1], "")

    def test_flags_outside_the_allowlist_are_refused(self):
        bad = [
            ["--add-dir", "/tmp"], ["--add-dir=/tmp"], ["--settings", "x.json"], ["--model", "x"], ["--effort", "low"],
            ["--resume", SID], ["--session-id", SID], ["--mcp-config", "x"], ["--plugin-dir", "/x"], ["hello"], ["/model"],
            ["-n"], ["--name"], ["-n", "-x"], ["-n", ""], ["-n", "a\tb"], ["-n", "x" * 121], ["-nfoo"], ["-n=foo"],
            ["--remote-control", "-n"], ["--remote-control=-x"], ["--remote-control=a\x00b"],
            ["-n", "a", "-n", "b"], ["--remote-control", "--remote-control"],
            ["--permission-mode"], ["--permission-mode", "default"], ["--permission-mode", "Plan"],
            ["--permission-mode", "dontAsk"], ["--permission-mode", ""], ["--permission-mode", "plan", "--permission-mode", "auto"],
            ["--remote-control-session-name-prefix", "x"], ["--chrome"], ["--", "x"], [1], "--chrome", {"-n": "x"},
        ]
        for flags in bad:
            with self.subTest(flags=flags):
                self.assertEqual(self.t.check_flags("claude", flags), (None, "bad_flag"))
        for flags in (["--dangerously-skip-permissions"], ["--allow-dangerously-skip-permissions"],
                      ["--permission-mode", "bypassPermissions"], ["--permission-mode=bypassPermissions"],
                      ["-n", "a", "--dangerously-skip-permissions"]):
            with self.subTest(flags=flags):
                self.assertEqual(self.t.check_flags("claude", flags), (None, "skip_permissions"))
        for kind in ("codex", "shell", "openclaw", None):
            self.assertEqual(self.t.check_flags(kind, ["--remote-control"]), (None, "bad_flag"))
            self.assertEqual(self.t.check_flags(kind, []), ((), ""))

    def test_permission_modes_follow_the_cli_help(self):
        """閉じた正の一覧は実物の --help の列挙に合わせた（default は列挙に無い・権限の確認を飛ばす値は持たない）。"""
        modes = self.t.permission_modes("claude")
        self.assertEqual(modes, tuple(TOOLS["claude"]["permissionModes"]))
        self.assertNotIn("default", modes)
        self.assertNotIn("bypassPermissions", modes)
        self.assertEqual(self.t.permission_modes("codex"), ())

    def test_broken_table_allows_only_unspecified(self):
        broken = self.h.root / "tools.json"
        for content in ("{", "null", "[1]", "[{}]", json.dumps([{"id": "claude", "efforts": ["low", "low"], "models": []}]),
                        json.dumps([{"id": "claude", "efforts": ["low"], "models": [], "permissionModes": ["bypassPermissions"]}])):
            broken.write_text(content, encoding="utf-8")
            with mock.patch.object(self.t, "CATALOG", broken):
                self.assertEqual(self.t.check("claude", None, ""), ("", ""))
                self.assertEqual(self.t.check("claude", TOOLS["claude"]["models"][0]["id"], None)[0], None)
                self.assertEqual(self.t.check("claude", None, "low")[1], None)
                self.assertEqual(self.t.check_flags("claude", ["--permission-mode", "plan"]), (None, "bad_flag"))
                # 【8】表を有効に読めていない間は、許可リストの旗（スマホから触る・名前）も通さない＝空の並びだけ
                for flags in (["--remote-control"], ["-n", "x"], ["--remote-control", "work"]):
                    self.assertEqual(self.t.check_flags("claude", flags), (None, "bad_flag"), (content, flags))
                self.assertEqual(self.t.check_flags("claude", []), ((), ""))
        # 表は読めても Claude の行に --permission-mode の一覧が無い（欠けた表）＝同じく空の並びだけ
        rows = json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))
        for row in rows:
            row.pop("permissionModes", None)
        broken.write_text(json.dumps(rows), encoding="utf-8")
        with mock.patch.object(self.t, "CATALOG", broken):
            self.assertEqual(self.t.check_flags("claude", ["--remote-control"]), (None, "bad_flag"))
            self.assertEqual(self.t.check_flags("claude", ["-n", "x"]), (None, "bad_flag"))
        # 知らない欄（R143 の roles・minCli など）では落ちない
        rows = json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))
        for row in rows:
            row["roles"] = {"light": {"model": "x", "effort": "low"}}
            row["minCli"] = "0.0.1"
        broken.write_text(json.dumps(rows), encoding="utf-8")
        with mock.patch.object(self.t, "CATALOG", broken):
            model = TOOLS["codex"]["models"][0]["id"]
            self.assertEqual(self.t.check("codex", model, "ultra"), (model, "ultra"))


class TermDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.h = TermHome()
        self.s = self.h.office
        self.cwd = self.h.folder("proj")
        self.pid = self.s.project_id_for(self.cwd)
        mock.patch.object(self.s.projects_index, "projects_json",
                          return_value={"projects": [{"cwd": self.cwd, "name": "proj", "lastActive": 1.0}]}).start()
        mock.patch.object(self.s, "office_json", return_value={"roster": []}).start()
        self.gates = []
        mock.patch.object(self.s, "_flag_gate_arm", side_effect=lambda gate, term_id: self.gates.append(gate)).start()

    def tearDown(self):
        mock.patch.stopall()
        self.h.close()

    def allowed_tail(self, kind, argv):
        """argv の実体の後ろが、許した旗と表の値と許可リストの旗だけか。"""
        rest = argv[1:]
        tool = TOOLS[kind]
        models = {m["id"] for m in tool["models"]}
        efforts = set(tool["efforts"])
        i = 0
        while i < len(rest):
            tok = rest[i]
            if kind == "claude" and tok == "--session-id":
                self.assertEqual(rest[i + 1], SID)
                i += 2
            elif kind == "claude" and tok == "--model" or kind == "codex" and tok == "-m":
                self.assertIn(rest[i + 1], models)
                i += 2
            elif kind == "claude" and tok == "--effort":
                self.assertIn(rest[i + 1], efforts)
                i += 2
            elif kind == "codex" and tok == "-c":
                key, _, value = rest[i + 1].partition("=")
                self.assertEqual(key, "model_reasoning_effort")
                self.assertIn(value, efforts)
                i += 2
            elif kind == "claude" and (tok == "--remote-control" or tok.startswith("--remote-control=")):
                i += 1
            elif kind == "claude" and tok in ("-n", "--permission-mode"):
                i += 2
            else:
                self.fail(f"許可していない語が argv にある: {tok!r} in {argv}")

    def test_argv_only_carries_allowed_flags(self):
        flag_sets = [(), ("--remote-control",), ("-n", "名前"), ("--permission-mode", "plan"),
                     ("--remote-control", "-n", "x", "--permission-mode", "auto")]
        for kind in ("claude", "codex"):
            for model in [""] + [m["id"] for m in TOOLS[kind]["models"]]:
                efforts = [""] + ([e for e in TOOLS[kind]["efforts"]] if not model else
                                  next(m["efforts"] for m in TOOLS[kind]["models"] if m["id"] == model))
                for effort in efforts:
                    for flags in (flag_sets if kind == "claude" else [()]):
                        argv, _gate, why = self.s.term_spec(kind, SID if kind == "claude" else None, model, effort, "new", flags)
                        self.assertEqual(why, "", (kind, model, effort, flags))
                        self.allowed_tail(kind, argv)
                        self.assertNotIn("/model", " ".join(argv))

    def test_unspecified_means_no_flags(self):
        self.assertEqual(self.s.term_spec("claude", SID, "", "", "new")[:2], ([self.h.cli["claude"], "--session-id", SID], None))
        self.assertEqual(self.s.term_spec("claude", SID, None, None, "new", ())[:2], ([self.h.cli["claude"], "--session-id", SID], None))
        self.assertEqual(self.s.term_spec("codex", None, "", "", "new")[:2], ([self.h.cli["codex"]], None))
        for body in ({"kind": "claude"}, {"kind": "codex"}, {"kind": "claude", "model": "", "effort": None, "name": ""}):
            code, raw = handler_call(self.s, "POST", "/api/term/open", {**body, "projectId": self.pid})
            self.assertEqual(code, 200, raw)
        self.assertEqual(self.gates, [], "指定なしの起動で旗の門を仕掛けた（旗を付けた）")

    def test_term_spec_refuses_what_the_route_would_refuse(self):
        """term_spec は呼び手を信じない（R142 の起こし口・出口 H・B も同じ 1 本を通る）。"""
        model = TOOLS["claude"]["models"][0]["id"]
        for args, why in [
            (("claude", SID, "no-such", "", "new"), "bad_model"),
            (("claude", SID, model, "ultra", "new"), "bad_effort"),
            (("claude", SID, "", "", "new", ["--add-dir", "/"]), "bad_flag"),
            (("claude", SID, "", "", "new", ["--dangerously-skip-permissions"]), "skip_permissions"),
            (("claude", SID, "", "", "new", ["--permission-mode", "bypassPermissions"]), "skip_permissions"),
            (("claude", SID, "", "", "resume"), "bad_mode"),
            (("claude", "not-a-uuid", "", "", "new"), "bad_session"),
            (("codex", SID, "", "", "new"), "bad_session"),
            (("codex", None, "", "", "new", ["--remote-control"]), "bad_flag"),
            (("nope", None, "", "", "new"), "bad_kind"),
        ]:
            with self.subTest(args=args):
                argv, gate, got = self.s.term_spec(*args)
                self.assertEqual((argv, gate, got), (None, None, why))

    def test_route_never_writes_default_settings(self):
        """M3 の経路（term_spec・open・旗の門）を書き込みの見張りの下で走らせ、既定の設定への書き込みが 0（子の CLI の書き込みは門 (d)）。"""
        home = self.h.home
        (home / ".claude" / "settings.json").write_text(json.dumps({"model": "keep", "effortLevel": "high"}), encoding="utf-8")
        (home / ".claude.json").write_text("{}", encoding="utf-8")
        (home / ".codex" / "config.toml").write_text('model = "keep"\n', encoding="utf-8")
        guarded = [home / ".claude" / "settings.json", home / ".claude" / "settings.local.json", home / ".claude.json",
                   home / ".codex" / "config.toml"]
        guarded = {os.path.realpath(p) for p in guarded}
        writes = []

        def hit(path):
            try:
                return os.path.realpath(os.fspath(path)) in guarded
            except TypeError:
                return False

        real_open, real_os_open = builtins.open, os.open
        real_replace, real_rename = os.replace, os.rename

        def spy_open(file, mode="r", *a, **kw):
            if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+") and hit(file):
                writes.append(("open", file))
            return real_open(file, mode, *a, **kw)

        def spy_os_open(path, flags, *a, **kw):
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND) and hit(path):
                writes.append(("os.open", path))
            return real_os_open(path, flags, *a, **kw)

        def spy_move(real):
            def inner(src, dst, *a, **kw):
                if hit(dst):
                    writes.append(("move", dst))
                return real(src, dst, *a, **kw)
            return inner

        def spy_path(name):
            real = getattr(pathlib.Path, name)

            def inner(self, *a, **kw):
                if hit(self):
                    writes.append((name, self))
                return real(self, *a, **kw)
            return inner

        # office_pty.open_term は差し替えない（本物の pty・偽の CLI はすぐ終わる）。「確かめた」を書く道（台帳の書き込み）まで
        # 見張りの下で通すため、窓の間の生死の確かめ（_flag_gate_watched＝読むだけ）は「動いていた」に差す
        with mock.patch("builtins.open", spy_open), mock.patch("os.open", spy_os_open), \
                mock.patch("os.replace", spy_move(real_replace)), mock.patch("os.rename", spy_move(real_rename)), \
                mock.patch.object(pathlib.Path, "write_text", spy_path("write_text")), \
                mock.patch.object(pathlib.Path, "write_bytes", spy_path("write_bytes")), \
                mock.patch.object(pathlib.Path, "touch", spy_path("touch")), \
                mock.patch.object(self.s, "_flag_gate_watched", return_value=True):
            for kind in ("claude", "codex"):
                for model in [m["id"] for m in TOOLS[kind]["models"]]:
                    _argv, gate, why = self.s.term_spec(kind, SID if kind == "claude" else None, model, "low", "new")
                    self.assertEqual(why, "")
                    self.assertEqual(self.s._flag_gate_finish(gate), "verified")
                code, raw = handler_call(self.s, "POST", "/api/term/open",
                                         {"kind": kind, "projectId": self.pid, "model": TOOLS[kind]["models"][-1]["id"],
                                          "effort": "low"})
                self.assertEqual(code, 200, raw)
        self.assertEqual(writes, [], "M3 の経路が既定の設定へ書いた")
        self.assertEqual(json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8")),
                         {"model": "keep", "effortLevel": "high"})

    def test_open_never_types_into_the_terminal(self):
        """新しく始める経路は Term.write を呼ばない（自動の打鍵が無い・運ぶのは画面の人の打鍵だけ）。本物の pty・偽の CLI。"""
        with mock.patch.object(self.s.office_pty.Term, "write", side_effect=AssertionError("Term.write")) as write:
            for body in ({"kind": "claude"}, {"kind": "codex", "model": TOOLS["codex"]["models"][0]["id"]},
                         {"kind": "claude", "remoteControl": True, "name": "x"}):
                code, raw = handler_call(self.s, "POST", "/api/term/open", {**body, "projectId": self.pid})
                self.assertEqual(code, 200, raw)
            write.assert_not_called()

    def test_child_env_has_login_and_no_keys(self):
        """子の環境: ログインに要る USER・LOGNAME を持つ（無いと claude は未ログイン）・API の鍵になりうる変数は渡さない。"""
        seen = []

        def fake_open(argv, cwd=None, env=None, **_kw):
            seen.append(dict(env))
            term = mock.Mock()
            term.public.return_value = {"id": "e" * 16}
            return term, ""
        keys = {"ANTHROPIC_API_KEY": "zz-not-a-real-key", "ANTHROPIC_AUTH_TOKEN": "zz-not-a-real-token",
                "OPENAI_API_KEY": "zz-not-a-real-key", "OFFICE_HOME": str(self.h.home)}
        with mock.patch.dict(os.environ, {**keys, "USER": "fixture-user"}), \
                mock.patch.object(self.s.office_pty, "open_term", side_effect=fake_open):
            for kind in ("claude", "codex"):
                code, raw = handler_call(self.s, "POST", "/api/term/open", {"kind": kind, "projectId": self.pid})
                self.assertEqual(code, 200, raw)
        for env in seen:
            self.assertEqual((env.get("USER"), env.get("LOGNAME")), ("fixture-user", "fixture-user"))
            self.assertTrue(env.get("HOME") and env.get("PATH"))
            for name in keys:
                self.assertNotIn(name, env, f"子の環境に {name} を渡した")


if __name__ == "__main__":
    unittest.main()
