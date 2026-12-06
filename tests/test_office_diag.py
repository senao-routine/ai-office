# -*- coding: utf-8 -*-
"""R105: β の「診断情報をコピー」（server/office_diag.py）の門。

- 本文・フォルダ名・プロジェクト名・セッション名・URL・トークンが文に混ざらない（office_json に全部入れて確かめる）
- 数（セッション・プロジェクト・状態・読み取り元・中継の %）が合う
- ログは行の中身を写さず、警告の行数と例外の型の名前だけ
- 壊れた形（None・型違い）でも落ちない
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import office_diag as od  # noqa: E402

SECRET_BITS = [
    "/Users/someone/project/secret-app", "secret-app", "ひみつの企画", "sess-abcdef123456",
    "please refactor the billing module", "sk-ant-api03-XXXXXXXX", "https://example.invalid/hook",
    "パスワードは 1234", "someone@example.invalid",
]


def office():
    emp = lambda i, st: {"session": f"sess-abcdef12345{i}", "state": st, "name": "ひみつの企画",
                         "cwd": "/Users/someone/project/secret-app", "title": "please refactor the billing module",
                         "feed": ["パスワードは 1234 https://example.invalid/hook"], "question": "sk-ant-api03-XXXXXXXX"}
    return {
        "v": 2, "app": {"version": "3.0.0-rc.1"},
        "officeName": "someone@example.invalid",
        "setup": {"hookInstalled": True, "eventsWired": False, "approvalWired": True},
        "counts": {"working": 2, "waiting": 1, "resting": 1},
        "sources": {"claude": {"fg": 3, "bg": 1, "agentsCli": False}, "codex": {"connected": True, "n": 2},
                    "openclaw": {"connected": False}},
        "relay": {"rows": 10, "limit": 100000, "pct": 7, "level": 0},
        "roster": [{"name": "ひみつの企画", "projectId": "abc", "sessions": [{"session": "sess-abcdef123456"}]},
                   {"name": "secret-app", "projectId": "def", "sessions": []}],
        "employees": [emp(0, "working"), emp(1, "working"), emp(2, "waiting"), emp(3, "resting")],
        "history": [{"text": "please refactor the billing module", "to": "secret-app"}],
        "templates": [{"label": "x", "text": "パスワードは 1234"}],
    }


ENV = {"os": "macOS 15.1", "arch": "arm64", "python": "3.14.0", "logs": {}, "now": 1_800_000_000}


class DiagTest(unittest.TestCase):
    def test_no_names_paths_or_bodies(self):
        for lang in ("ja", "en"):
            text = od.build(office(), ENV, lang)
            for bit in SECRET_BITS:
                self.assertNotIn(bit, text, f"{lang}: {bit!r} が診断に混ざった")
            self.assertNotIn("/Users/", text)
            self.assertNotIn("http", text)

    def test_counts(self):
        text = od.build(office(), ENV, "ja")
        self.assertIn("版: 3.0.0-rc.1（データ v2）", text)
        self.assertIn("Mac: macOS 15.1 / arm64 / Python 3.14.0", text)
        self.assertIn("指示の受け取り=OK ／ 動きの記録=未設定 ／ 許可の代理応答=OK", text)
        self.assertIn("スマホ中継: 設定あり ／ 今日の使用量 7%", text)
        self.assertIn("セッション: 4（作業中 2・指示待ち 1・休憩 1）／ プロジェクト 2", text)
        self.assertIn("Claude Code 前面 3・裏 1 ／ Codex 2 ／ OpenClaw なし", text)
        en = od.build(office(), ENV, "en")
        self.assertIn("Sessions: 4 (working 2, waiting 1, resting 1) / projects 2", en)

    def test_relay_unset_and_broken_shapes(self):
        o = office()
        o["relay"] = None
        self.assertIn("スマホ中継: 未設定", od.build(o, ENV, "ja"))
        for bad in (None, [], "x", {"counts": "x", "setup": None, "sources": [], "roster": "y", "employees": 3}):
            text = od.build(bad, {}, "ja")
            self.assertIn("AI Office 診断情報", text)
            self.assertIn("セッション: 0", text)

    def test_logs_count_kinds_without_copying_lines(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "office.daemon.log").write_text(
                "⚠ watch_loop: [Errno 2] No such file: '/Users/someone/project/secret-app/x.jsonl'\n"
                "Traceback (most recent call last):\n"
                "ConnectionResetError: [Errno 54] peer https://example.invalid/hook\n"
                "ok line ひみつの企画\n", encoding="utf-8")
            Path(d, "relay.daemon.log").write_text("[2026-10-03 18:07:29] 🔌 WS接続\nTimeoutError: x\n",
                                                   encoding="utf-8")
            env = dict(ENV, logs=od.log_summary(d))
            self.assertEqual(env["logs"]["office.daemon.log"]["warn"], 3)
            self.assertEqual(env["logs"]["office.daemon.log"]["kinds"], {"ConnectionResetError": 1})
            text = od.build(office(), env, "ja")
            self.assertIn("ログ（本体）: 警告の行 3（ConnectionResetError ×1）", text)
            self.assertIn("ログ（中継の配達員）: 警告の行 1（TimeoutError ×1）", text)
            for bit in SECRET_BITS + ["No such file", "peer", "WS接続"]:
                self.assertNotIn(bit, text)

    def test_auto_recovering_ws_disconnects_are_counted_apart_from_warnings(self):
        """plan.md 追加（E 節の後）: relay_agent.py の『⚠ WS切断（…連続N回目）』は自動で戻る
        （1日15〜20回が平常）。これを素の警告行と同じ数に混ぜると、本人には実際より多く見える。"""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "relay.daemon.log").write_text(
                "⚠ WS切断（120s生存・連続1回目）: ConnectionResetError peer closed\n"
                "⚠ WS切断（45s生存・連続2回目）: TimeoutError\n"
                "Traceback (most recent call last):\n"
                "ConnectionResetError: [Errno 54]\n", encoding="utf-8")
            logs = od.log_summary(d)
            self.assertEqual(logs["relay.daemon.log"]["wsReconnect"], 2)
            self.assertEqual(logs["relay.daemon.log"]["warn"], 2)      # Traceback 行＋ConnectionResetError 行だけ
            env = dict(ENV, logs=logs)
            text = od.build(office(), env, "ja")
            self.assertIn("警告の行 2", text)
            self.assertIn("自動で戻った切断 2 回", text)
            self.assertNotIn("peer closed", text)
            en = od.build(office(), env, "en")
            self.assertIn("auto-recovered disconnects 2", en)

    def test_missing_log_dir(self):
        self.assertEqual(od.log_summary(None), {})
        self.assertEqual(od.log_summary("/nonexistent/dir/for/test"), {})
        self.assertIn("ログ: 見つかりません", od.build(office(), ENV, "ja"))

    def test_collect_env_shape(self):
        env = od.collect_env(None)
        self.assertEqual(set(env), {"os", "arch", "python", "logs", "now"})
        self.assertNotIn("/Users/", repr(env))


def identity(**over):
    """office_identity.summary() の形（R144-M3-S1a）＋常駐のメモリの直近の場所。"""
    base = {"windowH": 24, "hours": 24, "spanH": 23.5, "q": 1234, "qok": 1233, "okRate": 1233 / 1234, "p95": 500,
            "why": {"no_cli": 0, "timeout": 1, "exit": 0, "too_big": 0, "not_json": 0, "not_list": 0, "bad_row": 0},
            "ri": 24000, "rbad": 0, "rowsOkRate": 1.0, "keys": 0, "uk": 0, "ukq": 0, "ukall": 0, "dupq": 0,
            "obs": 120, "tfail": 0, "dok": 119, "diffRate": 119 / 120, "dd": {"-2": 0, "-1": 1, "0": 119, "1": 0, "2": 0},
            "cand": 2, "cshape": {"resume": 1, "other": 1, "config": 0, "install": 0, "migrate-installer": 0,
                                  "setup-token": 0},
            "rego": 120, "regm": {"missing": 0, "sid": 2, "start": 0}, "regp": 0, "orph": 0,
            "place": {"tmux": 12, "room": 6, "gui": 5}, "observing": True}
    base.update(over)
    return base


class IdentityLineTest(unittest.TestCase):
    """R144-M3-S1a: 識別の 1 行（ja/en）。数と閉じた鍵だけ＝名前・パス・セッション id・引数は混ざらない。"""

    def test_line_ja_and_en(self):
        ja = od.build(office(), dict(ENV, identity=identity()), "ja")
        self.assertIn("識別（直近 24 時間）: 照会 1234（成功 99.9%・p95 ≤ 0.5 秒・失敗 timeout 1）", ja)
        self.assertIn("行の pid・sid・開始 100.0%（鍵の新種 0 回・知らない種類 0 行）", ja)
        self.assertIn("ps の数え方との差 ±1 以内 99.2%（観測 120）", ja)
        self.assertIn("登録簿の食い違い 続いた 0・見えた 2", ja)
        self.assertIn("free を止めた 候補 2 回（resume 1・other 1）・新種 0 回（全会話 0）", ja)
        self.assertIn("直近の場所 tmux 12・gui 5・room 6", ja)
        en = od.build(office(), dict(ENV, identity=identity()), "en")
        self.assertIn("Identity (last 24 h): queries 1234 (ok 99.9%, p95 ≤ 0.5 s, fails timeout 1)", en)
        self.assertIn("last places tmux 12, gui 5, room 6", en)
        self.assertNotRegex(en, r"[ぁ-んァ-ン一-龥]")                          # en に日本語が混ざらない
        self.assertIn("p95 5 秒超", od.identity_line(identity(p95=10 ** 6), "ja"))

    def test_no_identity_no_line_and_empty_counts(self):
        self.assertNotIn("識別", od.build(office(), ENV, "ja"))                 # 渡されなければ行を出さない（今までの文のまま）
        self.assertIn("識別: まだ照会の記録がありません", od.build(office(), dict(ENV, identity=identity(q=0)), "ja"))
        for bad in ([], "x", 3, None):
            text = od.build(office(), dict(ENV, identity=bad), "ja")
            self.assertNotIn("識別", text)
        broken = identity(q="5", okRate="x", p95=True, why=[], place="tmux", cshape=None, regm=[1])
        self.assertIn("識別: まだ照会の記録がありません", od.identity_line(broken, "ja"))
        odd = identity(okRate=7, p95=-1, why={"timeout": "3"}, place={"tmux": True})
        self.assertIn("成功 ?・p95 ?）", od.identity_line(odd, "ja"))

    def test_names_paths_and_ids_never_reach_the_line(self):
        """鍵の表に無い物は捨てる＝統計の鍵や値に何が紛れても文に出ない。"""
        leak = identity(why={"timeout": 1, "/Users/someone/project/secret-app": 4, "sess-abcdef123456": 2},
                        cshape={"resume": 1, "please refactor the billing module": 3},
                        place={"tmux": 2, "ひみつの企画": 9, "/Users/someone/project/secret-app": 1},
                        regm={"sid": 1, "sess-abcdef123456": 5},
                        session="sess-abcdef123456", cwd="/Users/someone/project/secret-app", name="ひみつの企画")
        for lang in ("ja", "en"):
            text = od.build(office(), dict(ENV, identity=leak), lang)
            for bit in SECRET_BITS:
                self.assertNotIn(bit, text, f"{lang}: {bit!r} が識別の行に混ざった")
            self.assertNotIn("/Users/", text)

    def test_closed_tables_match_their_sources(self):
        sys.path.insert(0, str(ROOT / "server"))
        import office_identity
        import session_identity
        import source_procs
        self.assertEqual(od._ID_WHERE, session_identity.WHERE_LABELS)
        self.assertEqual(od._ID_SHAPES, source_procs.CANDIDATE_SHAPES)
        self.assertEqual(od._ID_REG, office_identity.REG_KINDS)
        self.assertEqual(set(od._ID_FAILS) | {"bad_row"}, set(office_identity.WHY))
        self.assertEqual(od._ID_P95_MAX_MS, office_identity.LAT_EDGES_MS[-1])


class OverlayLineTest(unittest.TestCase):
    """R144-M3-S1b: agents の待ちの重ねの 1 行（ja/en・門 G2 の e）。数と止め札だけ＝名前・パス・セッション id は混ざらない。"""

    def test_line_ja_en_and_off(self):
        ov = {"on": True, "cand": 3, "changed": 2, "kept": 1, "ago": 4}
        ja = od.build(office(), dict(ENV, overlay=ov), "ja")
        self.assertIn("agents の待ちの重ね（直近の走査・4 秒前）: waiting を agents が替えた 2 行"
                      "（ask が無く agents が待ちと言った 3 行・最後まで waiting 1 行）", ja)
        en = od.build(office(), dict(ENV, overlay=ov), "en")
        self.assertIn("Agents waiting overlay (last scan, 4 s ago): changed to waiting by agents 2 "
                      "(no ask and agents said waiting 3, still waiting at the end 1)", en)
        self.assertNotRegex(en, r"[ぁ-んァ-ン一-龥]")
        self.assertIn("止めてある（office_config.json の agentsOverlay が false）",
                      od.overlay_line(dict(ov, on=False), "ja"))
        self.assertIn("off (agentsOverlay is false", od.overlay_line(dict(ov, on=False), "en"))

    def test_no_overlay_no_line_and_odd_values_never_reach_the_line(self):
        self.assertNotIn("agents の待ちの重ね", od.build(office(), ENV, "ja"))     # 渡されなければ行を出さない
        for bad in ([], "x", 3, None):
            self.assertNotIn("agents の待ちの重ね", od.build(office(), dict(ENV, overlay=bad), "ja"))
        leak = {"on": "sess-abcdef123456", "cand": "/Users/someone/project/secret-app", "changed": True,
                "kept": -1, "ago": "ひみつの企画", "name": "please refactor the billing module"}
        for lang in ("ja", "en"):
            text = od.build(office(), dict(ENV, overlay=leak), lang)
            for bit in SECRET_BITS:
                self.assertNotIn(bit, text, f"{lang}: {bit!r} が重ねの行に混ざった")
            self.assertNotIn("/Users/", text)
        self.assertIn("替えた 0 行（ask が無く agents が待ちと言った 0 行・最後まで waiting 0 行）", od.overlay_line(leak, "ja"))


class FlagGateLineTest(unittest.TestCase):
    """R144-M3-S2a: 旗の門の 1 行（ja/en）。版は x.y.z 風の形を通った物だけ・状態は閉じた語の表だけ＝名前・パスは混ざらない。"""

    def gate(self, **kw):
        base = {"strict": False,
                "claude": {"version": "2.1.321", "dev": "2.1.321", "state": "verified"},
                "codex": {"version": "0.170.0", "dev": "0.169.0", "state": "unchecked"}}
        base.update(kw)
        return base

    def test_line_ja_and_en(self):
        ja = od.build(office(), dict(ENV, flagGate=self.gate()), "ja")
        self.assertIn("旗の門（モデルと effort の指定）: Claude Code 2.1.321 確かめた／"
                      "Codex 0.170.0 まだ確かめていない（開発で確かめた版 0.169.0 と違う）・厳しい形 オフ", ja)
        en = od.build(office(), dict(ENV, flagGate=self.gate(strict=True)), "en")
        self.assertIn("Flag gate (model and effort): Claude Code 2.1.321 verified / "
                      "Codex 0.170.0 not checked yet (differs from the developer-checked 0.169.0), strict on", en)
        self.assertNotRegex(en, r"[ぁ-んァ-ン一-龥]")
        blocked = od.flag_gate_line(self.gate(claude={"version": "2.1.322", "dev": "2.1.321", "state": "blocked"},
                                              codex={"state": "none"}), "ja")
        self.assertIn("Claude Code 2.1.322 旗を止めた（開発で確かめた版 2.1.321 と違う）", blocked)
        self.assertIn("Codex ? CLI なし", blocked)

    def test_no_gate_no_line_and_odd_values_never_reach_the_line(self):
        self.assertNotIn("旗の門", od.build(office(), ENV, "ja"))
        for bad in ([], "x", 3, None):
            self.assertNotIn("旗の門", od.build(office(), dict(ENV, flagGate=bad), "ja"))
        leak = self.gate(claude={"version": "/Users/someone/project/secret-app", "dev": "ひみつの企画", "state": "sess-abcdef123456"},
                         codex={"version": "please refactor the billing module", "state": ["x"]}, strict="yes")
        for lang in ("ja", "en"):
            text = od.build(office(), dict(ENV, flagGate=leak), lang)
            for bit in SECRET_BITS:
                self.assertNotIn(bit, text, f"{lang}: {bit!r} が旗の門の行に混ざった")
            self.assertNotIn("/Users/", text)
        self.assertIn("Claude Code ? まだ確かめていない", od.flag_gate_line(leak, "ja"))
        self.assertIn("厳しい形 オフ", od.flag_gate_line(leak, "ja"), "真偽の true 以外を厳しい形と読んだ")


if __name__ == "__main__":
    unittest.main()
