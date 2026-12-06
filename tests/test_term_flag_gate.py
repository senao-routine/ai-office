# -*- coding: utf-8 -*-
"""R144-M3-S2a 旗の門（計画 3.5 の (c)(d)・実行時）: 旗つきの起動の前後で既定の設定（Claude の model・effortLevel／Codex の
model・model_reasoning_effort）を比べ、不変ならその版を手元の台帳（OFFICE_DATA/cli_attest_local.json・0600）に「確かめた」、
変わっていたら「旗を止めた」（鍵の名前と時刻だけ・値は書かない）と書き、以後その版では model・effort を flag_blocked_version で断る
（指定なしでは開ける）。通知と監査には変わった鍵の名前と前の値。cliFlagsStrict が真なら「確かめた」が無い版も断る。
差し戻し 1 回目の直し: 子に渡す HOME と比べる道筋は 1 本（_launch_home）・旗つきの起動は版をその場で引き直す（接尾辞まで鍵）・
止めた版は常駐のメモリにも持つ（台帳に書けなくても止まる）・TOML は書き方に沿って読み、言い切れない形は unknown・
窓の間に子が終わった回は「確かめた」の根拠にしない。
一時の HOME と偽の CLI だけ（tests/_term_home.py）。新しい版の最初の 1 回を写しで先に確かめる形（U16）はまだ作らない。"""
import json
import os
import pathlib
import stat
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _term_home import TermHome, handler_call  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS = {t["id"]: t for t in json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))}
SID = "01234567-89ab-4def-8123-456789abcdef"
MODEL = TOOLS["claude"]["models"][0]["id"]
CODEX_MODEL = TOOLS["codex"]["models"][0]["id"]


class FlagGateBase(unittest.TestCase):
    def setUp(self):
        self.h = TermHome()
        self.s = self.h.office
        self.settings = self.h.home / ".claude" / "settings.json"
        self.toml = self.h.home / ".codex" / "config.toml"
        self.cwd = self.h.folder("proj")
        self.pid = self.s.project_id_for(self.cwd)
        mock.patch.object(self.s.projects_index, "projects_json",
                          return_value={"projects": [{"cwd": self.cwd, "name": "proj", "lastActive": 1.0}]}).start()
        mock.patch.object(self.s, "office_json", return_value={"roster": []}).start()

    def tearDown(self):
        mock.patch.stopall()
        self.h.close()

    def gate(self, kind="claude", model=MODEL):
        argv, gate, why = self.s.term_spec(kind, SID if kind == "claude" else None, model, "", "new")
        self.assertEqual(why, "", why)
        self.assertIsNotNone(gate)
        return gate

    def finish(self, gate, alive=True):
        """窓の後の比べ直し。alive＝起こした端末の子が窓の間ずっと動いていた形（偽の端末で差す）。"""
        term = mock.Mock(alive=alive)
        term.proc.poll.return_value = None if alive else 1
        with mock.patch.object(self.s.office_pty, "get", side_effect=lambda tid: term if tid == "t" * 16 else None):
            return self.s._flag_gate_finish({**gate, "term": "t" * 16})

    def post(self, **body):
        code, raw = handler_call(self.s, "POST", "/api/term/open", {"projectId": self.pid, **body})
        return code, json.loads(raw)


class FlagGateTest(FlagGateBase):
    def setUp(self):
        super().setUp()
        self.launched = []

        def fake_open(argv, **kw):
            self.launched.append({"argv": list(argv), **kw})
            term = mock.Mock(id="d" * 16)
            term.public.return_value = {"id": "d" * 16}
            return term, ""
        mock.patch.object(self.s.office_pty, "open_term", side_effect=fake_open).start()

    def test_unchanged_settings_records_verified(self):
        self.settings.write_text(json.dumps({"model": "opus", "effortLevel": "high", "env": {"X": "1"}}), encoding="utf-8")
        self.assertEqual(self.finish(self.gate()), "verified")
        led = self.h.ledger()
        self.assertEqual(led["tools"]["claude"]["1.2.3"]["state"], "verified")
        self.assertEqual(stat.S_IMODE((self.h.data / "cli_attest_local.json").stat().st_mode), 0o600)
        self.assertEqual(set(led["tools"]["claude"]["1.2.3"]), {"state", "at"}, "台帳に値を書いた")
        self.assertEqual([r["result"] for r in self.h.audit("term_flag_gate")], ["verified"])
        self.assertFalse(self.h.notify.exists(), "変わっていないのに通知した")

    def test_changed_settings_blocks_the_version(self):
        self.settings.write_text(json.dumps({"model": "before-model", "effortLevel": "high"}), encoding="utf-8")
        gate = self.gate()
        self.settings.write_text(json.dumps({"model": "after-model", "effortLevel": "high"}), encoding="utf-8")
        self.assertEqual(self.finish(gate), "blocked")
        text = (self.h.data / "cli_attest_local.json").read_text(encoding="utf-8")
        entry = json.loads(text)["tools"]["claude"]["1.2.3"]
        self.assertEqual((entry["state"], entry["keys"]), ("blocked", ["model"]))
        for value in ("before-model", "after-model"):
            self.assertNotIn(value, text, "台帳に設定の値を書いた")
        note = self.h.notify.read_text(encoding="utf-8")
        self.assertIn("model", note)
        self.assertIn("before-model", note, "通知に前の値が無い")
        audit = self.h.audit("term_flag_gate")[-1]
        self.assertEqual((audit["result"], audit["keys"], audit["before"], audit["saved"]),
                         ("blocked", ["model"], {"model": "before-model"}, True))
        # 以後この版では指定を断る・指定なしでは開ける
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new"), (None, None, "flag_blocked_version"))
        self.assertEqual(self.s.term_spec("claude", SID, "", "low", "new")[2], "flag_blocked_version")
        self.assertEqual(self.s.term_spec("claude", SID, "", "", "new")[2], "")
        code, out = self.post(kind="claude", model=MODEL)
        self.assertEqual((code, out["error"]), (409, "flag_blocked_version"))
        code, out = self.post(kind="claude")
        self.assertEqual(code, 200, out)
        # 選び口の札: 変わった鍵の名前と、この起動の間なら前の値
        view = self.s.term_targets()["gate"]["claude"]
        self.assertEqual(view, {"state": "blocked", "keys": ["model"], "prev": {"model": "before-model"}})
        self.assertEqual(self.s.term_targets()["gate"]["codex"], {"state": "open"}, "Claude の止め札が Codex にも効いた")
        # 「旗を止めた」版は「確かめた」で上書きしない
        self.assertFalse(self.s._flag_ledger_mark("claude", "1.2.3", "verified"))
        self.assertEqual(self.h.ledger()["tools"]["claude"]["1.2.3"]["state"], "blocked")

    def test_new_version_starts_fresh(self):
        self.settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
        gate = self.gate()
        self.settings.write_text(json.dumps({"model": "b"}), encoding="utf-8")
        self.assertEqual(self.finish(gate), "blocked")
        self.h.set_version("claude", "1.2.4")
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "", "版が替わったのに旗を止めたまま")

    def test_strict_mode_refuses_unverified_versions(self):
        self.h.write_config({"cliFlagsStrict": True})
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version")
        self.assertEqual(self.s.term_targets()["gate"]["claude"], {"state": "strict"})
        self.assertEqual(self.s.term_spec("claude", SID, "", "", "new")[2], "", "厳しい形でも指定なしは開ける")
        self.assertTrue(self.s._flag_ledger_mark("claude", "1.2.3", "verified"))
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "")
        self.assertEqual(self.s.term_targets()["gate"]["claude"], {"state": "open"})
        self.h.write_config({"cliFlagsStrict": "yes"})              # 真偽の true だけが厳しい形
        self.h.set_version("claude", "1.2.9")
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "")

    def test_unknown_version_and_unreadable_settings(self):
        """版が読めない: 既定の形では通すが「確かめた」とは書かない（厳しい形では断る）・変わったら "?" で旗を止める。
        設定が読めない回は比べず（unknown）、台帳に書かない。"""
        self.h.set_version("claude", "no version here")
        argv, gate, why = self.s.term_spec("claude", SID, MODEL, "", "new")
        self.assertEqual((why, gate["version"]), ("", None))
        self.assertEqual(self.finish(gate), "verified")
        self.assertIsNone(self.h.ledger(), "版が分からないのに「確かめた」と書いた")
        self.h.write_config({"cliFlagsStrict": True})
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version", "版が分からないのに厳しい形で通した")
        self.assertEqual(self.s.term_targets()["gate"]["claude"], {"state": "strict"})
        self.h.write_config({})
        self.settings.write_text("{ not json", encoding="utf-8")
        gate = self.s.term_spec("claude", SID, MODEL, "", "new")[1]
        self.assertIsNone(gate["before"], "読めない設定を控えとして使った")
        self.assertEqual(self.finish(gate), "unknown")
        self.assertIsNone(self.h.ledger(), "比べられない回に台帳へ書いた")
        self.settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
        gate = self.s.term_spec("claude", SID, MODEL, "", "new")[1]
        self.settings.write_text(json.dumps({"model": "b"}), encoding="utf-8")
        self.assertEqual(self.finish(gate), "blocked")
        self.assertEqual(self.h.ledger()["tools"]["claude"]["?"]["state"], "blocked")
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version")

    def test_codex_config_toml(self):
        self.toml.write_text('# top\nmodel = "first"  # note\nmodel_reasoning_effort = \'high\'\napproval = "x"\n'
                             '[profiles.alt]\nmodel = "other"\n', encoding="utf-8")
        self.assertEqual(self.s._settings_snapshot("codex"), {"model": "first", "model_reasoning_effort": "high"})
        gate = self.gate("codex", CODEX_MODEL)
        self.toml.write_text('model = "first"\nmodel_reasoning_effort = "high"\n[profiles.alt]\nmodel = "changed"\n', encoding="utf-8")
        self.assertEqual(self.finish(gate), "verified", "表の中の値の変化を既定の変化と読んだ")
        gate = self.gate("codex", CODEX_MODEL)
        self.toml.write_text('model = "first"\nmodel_reasoning_effort = "low"\n', encoding="utf-8")
        self.assertEqual(self.finish(gate), "blocked")
        self.assertEqual(self.h.ledger()["tools"]["codex"]["1.2.3"]["keys"], ["model_reasoning_effort"])
        self.assertEqual(self.s.term_spec("codex", None, CODEX_MODEL, "", "new")[2], "flag_blocked_version")
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "", "Codex の止め札が Claude にも効いた")

    def test_route_arms_the_gate_only_for_flagged_launches(self):
        armed = []
        with mock.patch.object(self.s, "_flag_gate_arm", side_effect=lambda gate, term_id: armed.append((gate, term_id))):
            self.post(kind="claude")
            self.post(kind="claude", remoteControl=True, name="x")
            self.assertEqual(armed, [], "旗の無い起動で門を仕掛けた")
            self.post(kind="claude", model=MODEL)
            self.post(kind="codex", effort="low")
            self.assertEqual([(g["kind"], tid) for g, tid in armed], [("claude", "d" * 16), ("codex", "d" * 16)],
                             "見張りに起こした端末の id を渡していない")
            with mock.patch.object(self.s.office_pty, "open_term", return_value=(None, "too_many")):
                code, out = self.post(kind="claude", model=MODEL)
                self.assertEqual(code, 429)
            self.assertEqual(len(armed), 2, "起こせなかった起動で門を仕掛けた")

    # ── 差し戻し 1 回目（high 4・medium 1）──────────────────────────────────────────────
    def test_compares_the_home_the_child_gets(self):
        """【1】子に渡す HOME と、前後で比べる設定の道筋は 1 本（OFFICE_HOME と HOME が違っても、子の HOME の側を比べる）。"""
        child = self.h.root / "child-home"
        (child / ".claude").mkdir(parents=True)
        self.settings.write_text(json.dumps({"model": "office-home"}), encoding="utf-8")   # OFFICE_HOME の側（子は読まない）
        child_settings = child / ".claude" / "settings.json"
        child_settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(child)}):
            self.assertEqual(self.s._launch_home(), str(child))
            gate = self.gate()
            self.assertEqual(gate["home"], str(child))
            child_settings.write_text(json.dumps({"model": "b"}), encoding="utf-8")
            self.assertEqual(self.finish(gate), "blocked", "子の HOME の側の変化を見逃した（OFFICE_HOME の側を比べた）")
            armed = []
            with mock.patch.object(self.s, "_flag_gate_arm", side_effect=lambda g, tid: armed.append(g)):
                self.h.set_version("claude", "1.3.0")
                code, out = self.post(kind="claude", model=MODEL)
                self.assertEqual(code, 200, out)
        self.assertEqual(self.launched[-1]["env"]["HOME"], armed[-1]["home"], "子の HOME と比べる道筋が違う")
        self.assertEqual(armed[-1]["home"], str(child))

    def test_flagged_launch_reads_the_version_fresh(self):
        """【2】旗つきの起動は、実際に起こす実体の版をその場で引き直す（10 分の控えを使わない）・台帳の鍵は接尾辞まで含めた版。"""
        self.s.term_targets()                                   # 札のために版を引く（控えに 1.2.3）
        self.h.set_version("claude", "1.2.4", clear=False)      # CLI が裏で更新された（控えは古いまま）
        self.s._flag_ledger_mark("claude", "1.2.4", "blocked", ["model"])
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version",
                         "古い版の控えで新しい版を旗つきで起こした")
        self.h.set_version("claude", "1.2.5-alpha.1 (Fake Code)", clear=False)
        gate = self.gate()
        self.assertEqual(gate["version"], "1.2.5-alpha.1", "接尾辞を落とした版を鍵にした")
        self.s._flag_ledger_mark("claude", "1.2.5-alpha.1", "blocked", ["model"])
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version")
        self.h.set_version("claude", "1.2.5", clear=False)
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "", "接尾辞の違う版を同じ鍵にした")

    def test_block_holds_even_if_the_ledger_cannot_be_written(self):
        """【3】止めた版は常駐のメモリにも持つ（台帳に書けなくても、その常駐の間は止まる）・書けなかったことを通知と監査に出す。"""
        blocker = self.h.root / "not-a-folder"
        blocker.write_text("x", encoding="utf-8")
        with mock.patch.object(self.s, "_flag_ledger_path", return_value=blocker / "cli_attest_local.json"):
            self.settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
            gate = self.gate()
            self.settings.write_text(json.dumps({"model": "b"}), encoding="utf-8")
            self.assertEqual(self.finish(gate), "blocked")
            self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version",
                             "台帳に書けなかった版を旗つきで起こせた")
            self.assertEqual(self.s.term_targets()["gate"]["claude"]["state"], "blocked")
        audit = self.h.audit("term_flag_gate")[-1]
        self.assertEqual((audit["result"], audit["saved"]), ("blocked", False))
        self.assertIn("台帳に書けません", self.h.notify.read_text(encoding="utf-8"))

    def test_toml_forms_we_cannot_read_are_unknown(self):
        """【4】TOML は書き方に沿って読む。引用・点つきの鍵・インラインの表・複数行の文字列などで対象の鍵に当たりうる形は unknown
        （台帳に「確かめた」を書かない）。複数行の文字列の中の「model = 」は鍵にしない。"""
        snap = lambda text: (self.toml.write_text(text, encoding="utf-8"), self.s._settings_snapshot("codex"))[1]  # noqa: E731
        unknown = [
            '"model" = "a"\n', "'model' = \"a\"\n", '"mod\\u0065l" = "a"\n', 'model.x = 1\n', '"model".x = 1\n',
            'model = { name = "a" }\n', 'model = [\n "a",\n]\n', 'model = """\na\n"""\n', "model = '''a'''\n",
            '[model]\nx = 1\n', '[ "model" ]\nx = 1\n', 'model = "a"\nmodel = "b"\n', 'model = "a\n', 'model = "a" b\n',
            'note = """\nnever closed\n', 'x = [1,\n', '= 1\n', 'a b = 1\n', 'model =', 'model =\n', 'model = 5\n',
            'model = "a\\\nb"\n',
        ]
        for text in unknown:
            with self.subTest(text=text):
                self.assertIsNone(snap(text), f"言い切れない形を読めたことにした: {text!r}")
        known = {
            'model = "real"\nnote = """\nmodel = "fake"\n"""\n': {"model": "real", "model_reasoning_effort": None},
            'notify = ["a",\n "model = 1",\n]\nmodel = \'m\'  # c\n': {"model": "m", "model_reasoning_effort": None},
            'profiles.alt.model = "x"\nmodel_reasoning_effort = "high"\n': {"model": None, "model_reasoning_effort": "high"},
            'x = { model = "n" }\nmodel = "y"\r\n': {"model": "y", "model_reasoning_effort": None},
            '﻿model = "bom"\n': None,
        }
        for text, want in known.items():
            with self.subTest(text=text):
                self.assertEqual(snap(text), want)
        # 引用した鍵の変化は「確かめた」にならない（前は見落として確かめた）
        self.toml.write_text('"model" = "a"\n', encoding="utf-8")
        gate = self.gate("codex", CODEX_MODEL)
        self.toml.write_text('"model" = "b"\n', encoding="utf-8")
        self.assertEqual(self.finish(gate), "unknown")
        self.assertIsNone(self.h.ledger(), "読めない形の設定で「確かめた」を書いた")
        # JSON の側: 形が違う値も比べない
        for text in ('{"model": ["x"]}', '{"model": {"a": 1}}', "[1]", '"x"'):
            with self.subTest(json=text):
                self.settings.write_text(text, encoding="utf-8")
                self.assertIsNone(self.s._settings_snapshot("claude"), text)

    def test_child_that_ended_is_not_evidence(self):
        """【5】窓の間に子が終わっていた回は「確かめた」の根拠にしない（変わっていれば止めるのは同じ＝安全側）。"""
        self.settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
        self.assertEqual(self.finish(self.gate(), alive=False), "ended")
        self.assertIsNone(self.h.ledger(), "すぐ終わった子を根拠に「確かめた」と書いた")
        self.assertEqual(self.h.audit("term_flag_gate")[-1]["result"], "ended")
        self.assertEqual(self.s._flag_gate_finish(self.gate()), "ended", "見張る端末が分からないのに確かめた")
        gate = self.gate()
        self.settings.write_text(json.dumps({"model": "b"}), encoding="utf-8")
        self.assertEqual(self.finish(gate, alive=False), "blocked")

    # ── 差し戻し 2 回目 ─────────────────────────────────────────────────────────────
    def test_version_is_read_where_the_terminal_starts(self):
        """【1】旗つきの起動の版は、端末と同じ cwd・同じ環境（_launch_context＝_launch_home と _pty_env の 1 本）で引く
        （プロジェクトごとに版を切り替える shim の形）。台帳の鍵はその版。"""
        pathlib.Path(self.cwd, ".fake-version").write_text("2.0.0\n", encoding="utf-8")   # このプロジェクトの中だけ別の版
        launch = self.s._launch_context("claude", self.cwd)
        self.assertEqual((launch["cwd"], launch["home"]), (self.cwd, self.s._launch_home()))
        self.assertEqual(launch["env"], self.s._pty_env(self.h.cli["claude"], self.s._login_shell(), launch["home"]))
        _argv, gate, why = self.s.term_spec("claude", SID, MODEL, "", "new", launch=launch)
        self.assertEqual((why, gate["version"]), ("", "2.0.0"), "版を起動の場（端末の cwd）で引いていない")
        self.s._flag_ledger_mark("claude", "2.0.0", "blocked", ["model"])
        code, out = self.post(kind="claude", model=MODEL)
        self.assertEqual((code, out.get("error")), (409, "flag_blocked_version"), "常駐の cwd の版で判定した")
        pathlib.Path(self.cwd, ".fake-version").unlink()
        self.h.set_term_version("claude", "3.0.0")       # 端末の環境（TERM など）でだけ別の版
        self.s._flag_ledger_mark("claude", "3.0.0", "blocked", ["model"])
        code, out = self.post(kind="claude", model=MODEL)
        self.assertEqual((code, out.get("error")), (409, "flag_blocked_version"), "端末と違う環境で版を引いた")
        # 厳しい形: 常駐の場の版（1.2.3）を確かめてあっても、起動の場の版（3.0.0 は止めた・4.0.0 は未確認）では断る
        self.h.write_config({"cliFlagsStrict": True})
        self.s._flag_ledger_mark("claude", "1.2.3", "verified")
        self.h.set_term_version("claude", "4.0.0")
        code, out = self.post(kind="claude", model=MODEL)
        self.assertEqual((code, out.get("error")), (409, "flag_blocked_version"), "別の版の「確かめた」を使った")
        self.h.set_term_version("claude", None)
        self.h.write_config({})
        armed = []
        with mock.patch.object(self.s, "_flag_gate_arm", side_effect=lambda g, tid: armed.append(g)):
            code, out = self.post(kind="claude", model=MODEL)
        self.assertEqual(code, 200, out)
        self.assertEqual(armed[-1]["version"], "1.2.3")
        self.assertEqual(self.launched[-1]["env"], self.s._pty_env(self.h.cli["claude"], self.s._login_shell(),
                                                                   armed[-1]["home"]), "版を引いた環境と端末の環境が違う")

    def test_datetimes_and_other_values_do_not_hide_the_model(self):
        """【5】対象でない鍵の値（空白入りの日時・数・真偽・並び・インラインの表）は行の終わりまで読み飛ばす＝別の行の model の変化を見つける。"""
        body = ('last_checked = 2026-11-21 10:00:00Z\nstarted = 1979-05-27 07:32:00.999-07:00\nlocal = 1979-05-27 07:32:00\n'
                'day = 1979-05-27 # 日付だけ\nat = 07:32:00\nn = 1_000\nf = -6.626e-34\nbig = +inf\nok = true\nhex = 0xDEAD_beef\n'
                'dates = [1979-05-27 07:32:00Z, 1980-01-01]\nnotify = ["notify-send", "Codex"]\nenv = { A = "1", B = [1, 2] }\n'
                'wide = {\n  x = 1,  # 1.1 の書き方（改行と末尾の , ）\n  y = { z = 2 },\n}\n'
                '[mcp_servers.x]\ncommand = "npx"\nargs = ["-y", "pkg"]\nwhen = 2026-11-21 10:00:00\n')
        self.toml.write_text('model = "a"\n' + body, encoding="utf-8")
        self.assertEqual(self.s._settings_snapshot("codex"), {"model": "a", "model_reasoning_effort": None},
                         "空白入りの日時などで設定の全体を読めない扱いにした")
        gate = self.gate("codex", CODEX_MODEL)
        self.toml.write_text('model = "b"\n' + body, encoding="utf-8")
        self.assertEqual(self.finish(gate), "blocked", "空白入りの日時のある設定で既定の変化を見逃した")
        for text in ('when = 2026-11-21 10:00:00 extra\nmodel = "a"\n', 'x = { a = 1\nmodel = "a"\n'):
            with self.subTest(text=text):
                self.toml.write_text(text, encoding="utf-8")
                self.assertIsNone(self.s._settings_snapshot("codex"), "区切りを読めない形を読めたことにした")

    def test_a_broken_ledger_row_does_not_take_the_route_down(self):
        """【6】台帳の 1 行の形の違い（keys が数・at が文字・行が文字）で口全体を落とさない・blocked は保つ・形の違う keys は空の並び。"""
        (self.h.data / "cli_attest_local.json").write_text(json.dumps({"schema": 1, "tools": {
            "claude": {"1.2.3": {"state": "blocked", "at": "yesterday", "keys": 5}, "0.9.0": "weird",
                       "0.9.1": {"state": "verified", "at": True, "keys": ["model", 7]}},
            "codex": {"1.2.3": {"state": "verified", "at": 1, "keys": {"a": 1}}}}}), encoding="utf-8")
        code, raw = handler_call(self.s, "GET", "/api/term/targets")
        self.assertEqual(code, 200, raw)
        out = json.loads(raw)
        self.assertEqual(out["gate"]["claude"], {"state": "blocked", "keys": []}, "形の違う keys を空にしていない")
        self.assertEqual(out["gate"]["codex"], {"state": "open"})
        self.assertEqual(self.s.term_spec("claude", SID, MODEL, "", "new")[2], "flag_blocked_version", "止めた事を消した")
        self.assertEqual(self.s.term_spec("claude", SID, "", "", "new")[2], "")
        self.assertEqual(self.s.flag_gate_summary()["claude"]["state"], "blocked")
        self.assertTrue(self.s._flag_ledger_mark("claude", "1.2.4", "verified"), "形の違う行のある台帳に書けない")
        led = self.h.ledger()["tools"]["claude"]
        self.assertEqual((led["1.2.3"]["state"], led["1.2.4"]["state"]), ("blocked", "verified"))


class FlagGateRealTermTest(FlagGateBase):
    """本物の pty と偽の CLI: 起き続ける子なら窓の後に「確かめた」・すぐ終わる子なら書かない（本物の threading.Timer）。"""

    def launch_and_wait(self):
        with mock.patch.object(self.s, "FLAG_GATE_WAIT", 1.5):
            timers = []
            real_arm = self.s._flag_gate_arm
            with mock.patch.object(self.s, "_flag_gate_arm", side_effect=lambda g, tid: timers.append(real_arm(g, tid))):
                code, out = self.post(kind="claude", model=MODEL)
                self.assertEqual(code, 200, out)
            for timer in timers:
                timer.join(10)
        return out

    def test_long_running_child_is_verified(self):
        self.h.stay("claude")
        self.settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
        self.launch_and_wait()
        self.assertEqual(self.h.ledger()["tools"]["claude"]["1.2.3"]["state"], "verified")

    def test_child_that_exits_at_once_is_not_verified(self):
        self.settings.write_text(json.dumps({"model": "a"}), encoding="utf-8")
        out = self.launch_and_wait()
        term = self.s.office_pty.get(out["term"]["id"])
        deadline = time.monotonic() + 5
        while term is not None and term.alive and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNone(self.h.ledger(), "すぐ終わった子の起動を根拠に「確かめた」と書いた")
        self.assertEqual(self.h.audit("term_flag_gate")[-1]["result"], "ended")


if __name__ == "__main__":
    unittest.main()
