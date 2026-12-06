#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R53: ロボ→実ターミナルジャンプの単体テスト。

osascript/psは実行しない: FAKE注入（OFFICE_FAKE_FOCUS）とプロセス対応付けの
純関数（_match_proc）だけを検証する。実フォーカスは手動E2E（Automation TCC配下）。

R142-S3a: tmux の窓の会話は、置き場の地図（server/office_hosts.py）で窓まで選ぶ（TmuxFocusTest）。
偽の tmux（設定 tmuxBin で差す・命令を記録するだけ）と一時フォルダのソケットだけを使う＝本人の tmux には触れない。
前面化は OFFICE_FAKE_FRONT（osascript／open を起こさず印を書くだけ）。見るもの: select-window は 1 回の押下で 1 回・
宛先は =<セッション>:@<窓>・同じ会話へは 2 秒に 1 回（連打で本人の窓が踊らない）・アプリ専用の tmux と部屋の子へは打たない・
Origin なしの POST は 403 で tmux へ何も出さない。
"""
import http.client
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from tmux_fixture import FakeTmuxWorld, client, live_of, pane, ps_line, sid  # noqa: E402

spec = importlib.util.spec_from_file_location("office_focus_t", ROOT / "server" / "office_server.py")
office = importlib.util.module_from_spec(spec)
spec.loader.exec_module(office)


class MatchProcTest(unittest.TestCase):
    """cwd一致＋起動時刻の近さでプロセスを選ぶヒューリスティック（純関数）。"""

    PROCS = [
        {"pid": "100", "tty": "ttys000", "started": 1000.0, "cwd": "/Users/x/works"},
        {"pid": "200", "tty": "ttys001", "started": 5000.0, "cwd": "/Users/x/works"},
        {"pid": "300", "tty": "ttys002", "started": 3000.0, "cwd": "/Users/x/other"},
    ]

    def test_matches_by_cwd_and_closest_start(self):
        p = office._match_proc("/Users/x/works", 4800.0, self.PROCS)
        self.assertEqual(p["pid"], "200")
        p = office._match_proc("/Users/x/works", 1100.0, self.PROCS)
        self.assertEqual(p["pid"], "100")

    def test_without_first_ts_picks_newest(self):
        # --resume 等で時刻が使えないときは同cwdの最新プロセスへ縮退
        p = office._match_proc("/Users/x/works", None, self.PROCS)
        self.assertEqual(p["pid"], "200")

    def test_no_cwd_match_returns_none(self):
        self.assertIsNone(office._match_proc("/Users/x/nowhere", 1000.0, self.PROCS))
        self.assertIsNone(office._match_proc("", 1000.0, self.PROCS))
        self.assertIsNone(office._match_proc("/Users/x/works", 1000.0, []))

    def test_nfc_normalized_cwd_comparison(self):
        # macOSのNFD濁点パスでも一致する（パス比較はnfc揃え）
        import unicodedata
        nfd = unicodedata.normalize("NFD", "/Users/x/データ")
        self.assertNotEqual(nfd, unicodedata.normalize("NFC", nfd))  # 前提: 実際に別バイト列
        procs = [{"pid": "9", "tty": "ttys009", "started": 1.0, "cwd": nfd}]
        p = office._match_proc(unicodedata.normalize("NFC", "/Users/x/データ"), None, procs)
        self.assertIsNotNone(p)


class FakeFocusTest(unittest.TestCase):
    def test_fake_focus_writes_marker_and_skips_osascript(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "focus.marker"
            os.environ["OFFICE_FAKE_FOCUS"] = str(marker)
            try:
                ok, msg = office.focus_terminal("sess-fixture-0001")
            finally:
                del os.environ["OFFICE_FAKE_FOCUS"]
            self.assertTrue(ok)
            self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["session"],
                             "sess-fixture-0001")


START = 1700000000
TERMINAL = "/System/Applications/Utilities/Terminal.app"
# 本人の tmux（claude・セッション main）を Terminal から開いている形・アプリ専用の tmux・エディタ直・部屋の子・ssh のクライアント
FOCUS_TREE = "\n".join([
    ps_line(1, 0, "??", "/sbin/launchd"),
    ps_line(400, 1, "??", TERMINAL + "/Contents/MacOS/Terminal"),
    ps_line(401, 400, "ttys004", "login"), ps_line(402, 401, "ttys004", "-zsh"),
    ps_line(600, 402, "ttys004", "tmux -L claude attach -t main"),
    ps_line(650, 1, "??", "/usr/sbin/sshd"), ps_line(651, 650, "ttys050", "-zsh"),
    ps_line(652, 651, "ttys050", "tmux attach -t main"),
    ps_line(500, 1, "??", "/opt/homebrew/bin/tmux -L claude new-session -d -s main"),
    ps_line(510, 500, "ttys010", "/bin/zsh"), ps_line(511, 510, "ttys010", "claude"),
    ps_line(520, 500, "ttys011", "/bin/zsh"), ps_line(521, 520, "ttys011", "claude"),
    ps_line(700, 1, "??", "/opt/homebrew/bin/tmux -S /fixture/aioffice new-session -d -s aio-1"),
    ps_line(710, 700, "ttys020", "/fixture/bin/claude --session-id"),
    ps_line(800, 1, "??", "/Applications/Some Editor.app/Contents/MacOS/Some Editor"),
    ps_line(801, 800, "ttys030", "/usr/bin/login"), ps_line(802, 801, "ttys030", "-zsh"),
    ps_line(803, 802, "ttys030", "claude"),
    ps_line(900, 1, "??", "/opt/homebrew/bin/tmux"),
    ps_line(910, 900, "ttys040", "/bin/bash"),
    ps_line(911, 910, "ttys040", "/fixture/bin/claude remote-control --spawn"),
    ps_line(912, 911, "ttys040", "/fixture/bin/claude.exe --print --sdk-url"),
])
MINE, OTHER, APP, EDITOR, ROOM = sid(1), sid(2), sid(3), sid(4), sid(5)


class TmuxFocusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="tmux_focus_")
        cls.addClassCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / ".claude").mkdir()
        cls.config = home / "office_config.json"
        cls.config.write_text('{"projects": {}}\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(home), "OFFICE_DATA": str(home), "OFFICE_CONFIG": str(cls.config),
            "OFFICE_LANG": "ja", "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_TIMELINE": "0",
            "OFFICE_FAKE_NOTIFY": str(home / "notify.log"), "OFFICE_FAKE_CONFIRM": "deny"})
        env.start()
        cls.addClassCleanup(env.stop)
        os.environ.pop("OFFICE_FAKE_FOCUS", None)
        spec2 = importlib.util.spec_from_file_location("office_focus_tmux_t", ROOT / "server" / "office_server.py")
        cls.office = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(cls.office)
        cls.addClassCleanup(cls.office.office_pty.close_all)

    def setUp(self):
        self.oh = self.office.office_hosts
        self.tree_text = FOCUS_TREE                                      # 試験が足せる（ps の木）
        self.rows = [(511, MINE), (521, OTHER), (710, APP), (803, EDITOR), (912, ROOM)]
        self.live_value = None                                         # 試験が一覧の答えを差す（None＝rows から作る）
        self.w = FakeTmuxWorld(
            self, sockets=("claude", "aioffice", "default"), own_config=False,
            live=lambda max_age=None, newer_than=None: (self.live_value if self.live_value is not None
                                                        else live_of(self.rows)),
            tree=lambda: None if self.tree_text is None else self.office.source_procs.parse_ps(self.tree_text))
        # 設定 tmuxBin で偽の tmux を差す（office_server の load_config が office_config.json から読む本物の道）
        # tmuxFocus: 窓の切り替えは ⚙ で入れたときだけ動く（既定は切ってある＝下の TmuxFocusOffByDefaultTest）
        self.config.write_text(json.dumps({"projects": {}, "tmuxBin": str(self.w.bin), "tmuxFocus": True}), encoding="utf-8")
        self.w.set("claude", panes=[pane(500, START, "%5", 510, "@5"), pane(500, START, "%6", 520, "@6")],
                   clients=[client(600, "/dev/ttys004", START + 500), client(652, "/dev/ttys050", START + 900)])
        self.w.set("aioffice", panes=[pane(700, START + 100, "%0", 710, "@0", attached=0, session="aio-1")])
        self.w.set("default", panes=[pane(900, START + 5, "%0", 910, "@0", size="80x24", attached=0,
                                          session="rc-desk")])
        self.front = self.w.base / "front.jsonl"
        patcher = mock.patch.dict(os.environ, {"OFFICE_FAKE_FRONT": str(self.front)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = [100.0]
        clock = mock.patch.object(self.oh, "_mono", lambda: self.clock[0])
        clock.start()
        self.addCleanup(clock.stop)

    def selects(self):
        return [a for a in self.w.argvs() if len(a) > 2 and a[2] == "select-window"]

    def fronts(self):
        if not self.front.exists():
            return []
        return [json.loads(line) for line in self.front.read_text(encoding="utf-8").splitlines()]

    def post(self, body, headers=None):
        raw = json.dumps(body).encode("utf-8")
        hd = {"Host": "127.0.0.1:4780", "X-Office-Local": "1", "Origin": "http://127.0.0.1:4780",
              "Content-Type": "application/json", "Content-Length": str(len(raw))}
        for k, v in (headers or {}).items():
            if v is None:
                hd.pop(k, None)
            else:
                hd[k] = v
        msg = http.client.HTTPMessage()
        for k, v in hd.items():
            msg[k] = v
        h = self.office.Handler.__new__(self.office.Handler)
        h.path, h.command, h.request_version = "/api/terminal/focus", "POST", "HTTP/1.1"
        h.requestline = "POST /api/terminal/focus HTTP/1.1"
        h.client_address = ("127.0.0.1", 50000)
        h.headers, h.rfile, h.wfile = msg, io.BytesIO(raw), io.BytesIO()
        h.do_POST()
        head, _, rest = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b"\r\n", 1)[0].split()[1]), (json.loads(rest) if rest else None)

    def test_brings_the_terminal_forward_and_selects_the_window_once(self):
        ok, msg = self.office.focus_terminal(MINE)
        self.assertEqual((ok, msg), (True, "Terminal"))
        self.assertEqual(self.selects(), [["-S", str(self.w.path("claude")), "select-window", "-t", "=main:@5"]])
        self.assertEqual(self.fronts(), [{"app": TERMINAL, "tty": "ttys004"}])   # アプリが分かるクライアント（ssh は選ばない）
        self.assertEqual(self.w.commands("claude").count("list-clients"), 2)   # 選ぶ時と、打つ直前の確かめ
        for argv in self.selects():
            self.assertRegex(argv[4], r"\A=[^:]+:@[0-9]+\Z")                     # 宛先は必ずセッションの名前で修飾
        argvs = [a[2:] for a in self.w.argvs() if os.path.basename(a[1]) == "claude"]
        self.assertEqual(argvs[-3][:3], ["list-panes", "-t", "=main:@5"])        # 打つ直前に読み取りで同じ窓を確かめる
        self.assertEqual(argvs[-2][0], "list-clients")                           # 同じクライアントが同じセッションを開いている
        self.assertEqual(argvs[-1], ["select-window", "-t", "=main:@5"])

    # ── 差し戻し 1 回目の直し ──────────────────────────────────────────────
    def test_shared_pane_is_refused_and_never_selected(self):
        """1: 1 つの pane に会話が 2 本（鍵が無い）＝どれの窓か決められない＝前面化も select-window もしない。"""
        self.tree_text = FOCUS_TREE + "\n" + ps_line(513, 510, "ttys010", "claude")
        self.rows.append((513, sid(6)))
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("2 本以上", msg)
        self.assertEqual((self.selects(), self.fronts()), ([], []))
        self.assertNotIn("list-clients", self.w.commands())

    def test_split_window_is_selected_as_a_window(self):
        """1: 分割窓（panes）は窓を選んでよい（会話の pane がその窓に見える）。pane は選ばない。"""
        self.w.set("claude", panes=[pane(500, START, "%5", 510, "@5", panes=2), pane(500, START, "%9", 590, "@5", panes=2),
                                    pane(500, START, "%6", 520, "@6")])
        self.assertTrue(self.office.focus_terminal(MINE)[0])
        self.assertEqual([a[4] for a in self.selects()], ["=main:@5"])
        self.assertNotIn("select-pane", self.w.commands())

    def test_a_row_without_a_key_is_never_selected(self):
        """1: 理由の語に依らず、鍵（row.key）の無い行へは打たない（地図の行の鍵だけを消して渡す）。"""
        real = self.oh._get

        def keyless(max_age, newer_than):
            snap = real(max_age, newer_than)
            rows = dict(snap.hosts.by_sid)
            rows[MINE] = rows[MINE]._replace(key=None)
            snap.hosts = snap.hosts._replace(by_sid=rows)
            return snap
        with mock.patch.object(self.oh, "_get", side_effect=keyless):
            ok, _ = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertEqual((self.selects(), self.fronts()), ([], []))

    def test_unconfirmed_front_does_not_select(self):
        """2: 前面にできたと確かめられたとき（終了コード 0・Terminal で tty を指したらタブが見つかった印）だけ窓を選ぶ。"""
        os.environ.pop("OFFICE_FAKE_FRONT", None)
        answers, calls = [(1, ""), (0, "none\n"), (0, "ok\n")], []

        def run(argv):
            calls.append(list(argv))
            return answers.pop(0)
        with mock.patch.object(self.office, "_front_run", side_effect=run):
            first = self.office.focus_terminal(MINE)
            self.clock[0] += 0.5
            second = self.office.focus_terminal(MINE)
            self.clock[0] += 0.5
            third = self.office.focus_terminal(MINE)
        self.assertEqual((first[0], second[0], third[0]), (False, False, True))
        self.assertIn("前に出せません", first[1])
        self.assertIn("前に出せません", second[1])                    # タブが見つからない＝確かめられない
        self.assertEqual(len(self.selects()), 1)
        self.assertEqual([c[0] for c in calls], ["osascript"] * 3)
        self.assertIn("/dev/ttys004", calls[0][2])

    def test_old_path_keeps_its_answer(self):
        """2: tmux でない会話の今までの道は、前面化の終了コードに依らず今までどおりの答え（振る舞いを変えない）。"""
        os.environ.pop("OFFICE_FAKE_FRONT", None)
        procs = [{"pid": "803", "tty": "ttys030", "started": 0.0, "cwd": "/fixture/9"}]
        with mock.patch.object(self.office, "_session_meta", return_value=("/fixture/9", None)), \
                mock.patch.object(self.office, "_claude_procs", return_value=procs), \
                mock.patch.object(self.office, "_host_app", return_value="/Applications/Some Editor.app"), \
                mock.patch.object(self.office, "_front_run", return_value=(1, "")):
            self.assertEqual(self.office.focus_terminal(EDITOR), (True, "Some Editor"))
        self.assertEqual(self.selects(), [])

    def test_stale_row_does_not_take_the_old_path(self):
        """3: 一覧が読めず前回の行を引き継いだ（stale の）会話は、今までの道（cwd と時刻の近さ）へ落とさずに断る。"""
        meta = mock.Mock(return_value=("", None))
        with mock.patch.object(self.office, "_session_meta", meta):
            self.assertFalse(self.office.focus_terminal(EDITOR)[0])   # 今までの道（一時 HOME に transcript が無い）
            self.assertEqual(meta.call_count, 1)
            self.tree_text = None                                      # ps が読めない（一覧は読める）＝前回の行を引き継ぐ
            self.clock[0] += 0.5
            ok, msg = self.office.focus_terminal(EDITOR)
            self.assertFalse(ok)
            self.assertIn("確かめられません", msg)
            self.tree_text = FOCUS_TREE
            self.live_value = self.office.source_claude_bg._live_failed("timeout", 0.0)   # 一覧が読めない回も同じ
            self.clock[0] += 0.5
            ok, msg = self.office.focus_terminal(EDITOR)
        self.assertFalse(ok)
        self.assertIn("確かめられません", msg)
        self.assertEqual(meta.call_count, 1)

    def test_bad_list_gives_no_plan(self):
        """4: 一覧の形が破れた回（bad_row）の地図からは操作の計画を返さない（表示の行は残る）。"""
        rows = [{"kind": "interactive", "pid": 511, "sessionId": MINE, "startedAt": 978000000000, "status": "idle"},
                {"kind": "interactive", "sessionId": OTHER, "status": "idle"}]          # pid の無い行＝形の破れ
        self.live_value = self.office.source_claude_bg.parse_live(json.dumps(rows), at=0.0)
        self.assertEqual(self.live_value.why, "bad_row")
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("確かめられません", msg)
        self.assertEqual((self.selects(), self.fronts()), ([], []))
        self.assertIn(MINE, self.oh.hosts_json(max_age=10)["hosts"])               # 表示の行は今のまま

    def test_server_restart_between_plan_and_select_is_refused(self):
        """6: 前面化を待つ間にサーバーが立て直されたら、同じ名前と番号の別の窓を選ばない（打つ直前に確かめて断る）。"""
        real = self.office._front_app

        def restart_then_front(app, tty=""):
            self.w.set("claude", panes=[pane(501, START + 9, "%5", 510, "@5"), pane(501, START + 9, "%6", 520, "@6")])
            return real(app, tty)
        with mock.patch.object(self.office, "_front_app", side_effect=restart_then_front):
            ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("替わりました", msg)
        self.assertEqual(self.selects(), [])
        self.assertEqual(self.w.commands("claude")[-1], "list-panes")

    def test_linked_window_uses_the_session_a_local_terminal_shows(self):
        """7: 同じ窓が 2 つのセッションに載っていたら、ローカルの端末のアプリで開いている方を宛先にする。"""
        self.w.set("claude", panes=[pane(500, START, "%5", 510, "@5", session="aaa"),
                                    pane(500, START, "%5", 510, "@5", session="main"), pane(500, START, "%6", 520, "@6")],
                   clients=[client(652, "/dev/ttys050", START + 900, "aaa"), client(600, "/dev/ttys004", START + 500)])
        ok, _ = self.office.focus_terminal(MINE)
        self.assertTrue(ok)
        self.assertEqual([a[4] for a in self.selects()], ["=main:@5"])
        self.assertEqual(self.fronts(), [{"app": TERMINAL, "tty": "ttys004"}])

    def test_held_back_press_after_a_failure_reports_the_failure(self):
        """11: 間引いた押下は、直前の試みの結果を返す（失敗の直後の押し直しを「成功」と言わない）。"""
        self.w.set("claude", select_rc=1)
        self.assertFalse(self.office.focus_terminal(MINE)[0])
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("切り替えられません", msg)
        self.assertEqual(len(self.selects()), 1)

    # ── 差し戻し 2 回目の直し ──────────────────────────────────────────────
    def test_first_press_without_the_process_tree_is_refused(self):
        """2-1: 一覧は読めても ps の木が無い回は分類できない＝「行が無い」と分けて断る（今までの道へ落とさない）。"""
        meta = mock.Mock(return_value=("", None))
        self.tree_text = None
        with mock.patch.object(self.office, "_session_meta", meta):
            ok, msg = self.office.focus_terminal(EDITOR)
        self.assertFalse(ok)
        self.assertIn("確かめられません", msg)
        self.assertEqual(meta.call_count, 0)

    def test_conversation_switching_under_the_same_pid_is_not_selected(self):
        """2-2: 登録簿の sid が一覧の sid と食い違う（/clear の途中）＝鍵を付けない＝打たない。"""
        sessions = self.w.home / ".claude" / "sessions"
        sessions.mkdir()
        (sessions / "511.json").write_text(json.dumps({"sessionId": sid(99), "procStart": "Fri Dec 29 22:31:58 2000"}),
                                           encoding="utf-8")
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("確かめられません", msg)
        self.assertEqual((self.selects(), self.fronts()), ([], []))

    def test_a_dup_conversation_in_the_same_pane_still_shares_it(self):
        """2-3: 同じ pane のもう 1 本の会話が別のプロセスにも出て dup でも、pane を使う会話は 2 本＝共有＝鍵なし。"""
        self.tree_text = "\n".join([FOCUS_TREE, ps_line(513, 510, "ttys010", "claude"), ps_line(540, 1, "ttys060", "claude")])
        self.rows += [(513, sid(6)), (540, sid(6))]
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("2 本以上", msg)
        self.assertEqual((self.selects(), self.fronts()), ([], []))

    def test_pane_hidden_behind_a_zoomed_pane_is_refused(self):
        """2-4: ほかの pane が拡大表示中で対象の pane が見えない＝拡大も選んでいる pane も変えずに断る。見えていれば窓を選ぶ。"""
        self.w.set("claude", panes=[pane(500, START, "%5", 510, "@5", panes=2, zoomed=1, active=0),
                                    pane(500, START, "%9", 590, "@5", panes=2, zoomed=1, active=1),
                                    pane(500, START, "%6", 520, "@6")])
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("拡大", msg)
        self.assertEqual((self.selects(), self.fronts()), ([], []))
        self.assertFalse({"resize-pane", "select-pane"} & set(self.w.commands()))
        self.w.set("claude", panes=[pane(500, START, "%5", 510, "@5", panes=2, zoomed=1, active=1),
                                    pane(500, START, "%9", 590, "@5", panes=2, zoomed=1, active=0),
                                    pane(500, START, "%6", 520, "@6")])
        self.clock[0] += 0.5
        self.assertTrue(self.office.focus_terminal(MINE)[0])                       # 拡大されているのが対象の pane
        self.assertEqual([a[4] for a in self.selects()], ["=main:@5"])

    def test_pane_hidden_while_bringing_the_app_forward_is_refused(self):
        """2-4: 前面化を待つ間に、ほかの pane が拡大表示されて対象が隠れた＝打つ直前の確かめで断る（changed）。"""
        real = self.office._front_app

        def zoom_then_front(app, tty=""):
            self.w.set("claude", panes=[pane(500, START, "%5", 510, "@5", panes=2, zoomed=1, active=0),
                                        pane(500, START, "%9", 590, "@5", panes=2, zoomed=1, active=1),
                                        pane(500, START, "%6", 520, "@6")])
            return real(app, tty)
        with mock.patch.object(self.office, "_front_app", side_effect=zoom_then_front):
            ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("替わりました", msg)
        self.assertEqual(self.selects(), [])

    def test_select_window_while_unsettled_says_pending(self):
        """2-6: select_window 自身も、確定していない試みの間は「pending」（ok と言わない）。tmux へは何も出さない。"""
        with self.oh._FOCUS_LOCK:
            self.oh._FOCUS[MINE] = (self.clock[0], None)
        plan = {"path": str(self.w.path("claude")), "target": "=main:@5", "server": (500, START), "pane": "%5",
                "client": (600, "ttys004")}
        self.assertEqual(self.oh.select_window(MINE, plan), "pending")
        self.assertEqual(self.w.argvs(), [])
        with self.oh._FOCUS_LOCK:
            self.oh._FOCUS[MINE] = (self.clock[0], "ok")
        self.assertEqual(self.oh.select_window(MINE, plan), "ok")       # 確定した ok なら ok（打ち直さない）
        self.assertEqual(self.w.argvs(), [])

    def test_client_that_left_the_session_is_not_used(self):
        """2-5: 前面化を待つ間に、選んだクライアントが別のセッションへ移った＝打つ直前の確かめで断る（changed）。"""
        real = self.office._front_app

        def move_then_front(app, tty=""):
            self.w.set("claude", clients=[client(600, "/dev/ttys004", START + 500, "other")])
            return real(app, tty)
        with mock.patch.object(self.office, "_front_app", side_effect=move_then_front):
            ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("替わりました", msg)
        self.assertEqual(self.selects(), [])

    def test_press_while_the_previous_is_unsettled_is_pending(self):
        """2-6: 先の押下がまだ確かめている途中の押下は「処理中」（成功と言わない）。tmux へは何も出さない。"""
        with self.oh._FOCUS_LOCK:
            self.oh._FOCUS[MINE] = (self.clock[0], None)
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("処理中", msg)
        self.assertEqual(self.w.argvs(), [])

    def test_overlapping_presses_report_success_only_when_settled(self):
        """2-6: 重なった押下は、先の押下が確定するまで成功と返さない（select-window は 1 回）。"""
        real = self.oh._tmux
        gate, entered = threading.Event(), threading.Event()

        def slow(path, cmd, *args, **kw):
            if cmd == "list-panes" and "-t" in args and not entered.is_set():
                entered.set()
                gate.wait(5)
            return real(path, cmd, *args, **kw)
        out = {}
        with mock.patch.object(self.oh, "_tmux", side_effect=slow):
            first = threading.Thread(target=lambda: out.setdefault("a", self.office.focus_terminal(MINE)))
            first.start()
            self.assertTrue(entered.wait(5))
            out["b"] = self.office.focus_terminal(MINE)          # 先の押下が打つ直前の確かめの最中
            gate.set()
            first.join(5)
        self.assertEqual(out["a"], (True, "Terminal"))
        self.assertFalse(out["b"][0])
        self.assertIn("処理中", out["b"][1])
        self.assertEqual(len(self.selects()), 1)

    def test_without_a_list_reader_the_old_path_does_not_explore(self):
        """2-10: 一覧の読み手が無い・止めてある回は、ソケットも ps も探さずに分岐する（既知の行は stale として断る）。"""
        self.oh.snapshot()                                                         # 既知の行（tmux の会話）
        before = len(self.w.argvs())
        tree_calls = len(self.w.tree.calls)
        prev = self.oh.configure(live=None, reader=lambda: {"bin_": None, "env": {}})
        self.addCleanup(self.oh.configure, **prev)
        meta = mock.Mock(return_value=("", None))
        with mock.patch.object(self.office, "_session_meta", meta):
            ok, msg = self.office.focus_terminal(MINE)
            self.assertFalse(ok)
            self.assertIn("確かめられません", msg)                                # 既知の行は stale（今までの道へ落とさない）
            self.oh._reset()
            self.assertFalse(self.office.focus_terminal(EDITOR)[0])                 # 知らない行＝今までの道
            with mock.patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "0"}):
                self.oh.configure(reader=lambda: {"bin_": sys.executable, "env": {}})
                self.assertFalse(self.office.focus_terminal(EDITOR)[0])
        self.assertEqual(meta.call_count, 2)
        self.assertEqual((len(self.w.argvs()), len(self.w.tree.calls)), (before, tree_calls))   # 探していない

    def test_rapid_presses_select_once_per_two_seconds(self):
        for _ in range(5):
            self.assertTrue(self.office.focus_terminal(MINE)[0])
        self.assertEqual(len(self.selects()), 1)
        seen = len(self.w.argvs())
        self.clock[0] += 1.9
        self.assertTrue(self.office.focus_terminal(MINE)[0])
        self.assertEqual((len(self.selects()), len(self.w.argvs())), (1, seen))   # 間引いた押下は tmux へ何も出さない
        self.clock[0] += 0.2
        self.assertTrue(self.office.focus_terminal(MINE)[0])
        self.assertEqual(len(self.selects()), 2)
        self.assertEqual(len(self.fronts()), 2)

    def test_another_conversation_is_not_held_back(self):
        self.office.focus_terminal(MINE)
        self.office.focus_terminal(OTHER)
        self.assertEqual([a[4] for a in self.selects()], ["=main:@5", "=main:@6"])

    def test_app_tmux_and_room_are_never_selected(self):
        ok, msg = self.office.focus_terminal(APP)
        self.assertFalse(ok)
        self.assertIn("アプリ専用", msg)
        ok, msg = self.office.focus_terminal(ROOM)
        self.assertFalse(ok)
        self.assertIn("部屋", msg)
        self.assertEqual((self.selects(), self.fronts()), ([], []))
        self.assertNotIn("list-clients", self.w.commands())

    def test_editor_conversation_takes_the_old_path(self):
        """tmux の外の会話は今までの道（cwd と時刻の照合）へ＝tmux へは書かない（一時 HOME に transcript が無い＝見つからない）。"""
        ok, msg = self.office.focus_terminal(EDITOR)
        self.assertFalse(ok)
        self.assertIn("作業フォルダ", msg)
        self.assertEqual(self.selects(), [])

    def test_refusals_do_not_select(self):
        self.w.set("claude", clients=[client(652, "/dev/ttys050", START + 900)])     # アプリの分かるクライアントが無い
        ok, msg = self.office.focus_terminal(MINE)
        self.assertEqual((ok, self.selects(), self.fronts()), (False, [], []))
        self.assertIn("端末が見つかりません", msg)
        self.w.set("claude", clients=[client(600, "/dev/ttys004", START + 500)], fail=True)   # 照会の失敗＝確かめてから
        self.clock[0] += 0.5                                                        # 次の押下（押した時刻以降の地図を引く）
        ok, msg = self.office.focus_terminal(MINE)
        self.assertEqual((ok, self.selects()), (False, []))
        self.assertIn("確かめられません", msg)

    def test_a_refused_select_is_reported(self):
        self.w.set("claude", select_rc=1)
        ok, msg = self.office.focus_terminal(MINE)
        self.assertFalse(ok)
        self.assertIn("切り替えられません", msg)
        self.assertEqual(len(self.selects()), 1)                                    # 打ち直さない（1 回の押下で 1 回）

    def test_post_without_origin_is_refused_before_tmux(self):
        code, out = self.post({"session": MINE}, {"Origin": None})
        self.assertEqual((code, (out or {}).get("error")), (403, "browser origin required"))
        self.assertEqual((self.w.argvs(), self.fronts()), ([], []))               # 読み取りも含めて tmux へ何も出さない
        code, out = self.post({"session": MINE})
        self.assertEqual((code, out.get("ok"), out.get("app")), (200, True, "Terminal"))
        self.assertEqual(len(self.selects()), 1)



class TmuxFocusOffByDefaultTest(TmuxFocusTest):
    """R142-S3a（本人の裁定 2026-11-22）: tmux の窓まで切り替える枝は、設定 tmuxFocus が真のときだけ。既定は切ってある。
    土台は TmuxFocusTest と同じ（偽の tmux・偽の前面化）。上の検査は引き継がない（下で消す）。"""

    def off(self, **more):
        self.config.write_text(json.dumps(dict({"projects": {}, "tmuxBin": str(self.w.bin)}, **more)), encoding="utf-8")

    def test_default_is_off_and_tmux_is_never_touched(self):
        for cfg in ({}, {"tmuxFocus": False}, {"tmuxFocus": "true"}, {"tmuxFocus": 1}, {"tmuxFocus": None}):
            with self.subTest(cfg=cfg):
                self.off(**cfg)
                self.assertFalse(self.office.tmux_focus_enabled())
                with mock.patch.object(self.oh, "focus_plan", side_effect=AssertionError("切ってあるのに地図を引いた")), \
                        mock.patch.object(self.oh, "select_window", side_effect=AssertionError("切ってあるのに窓を選んだ")), \
                        mock.patch.object(self.office, "_session_meta", return_value=("", None)):
                    ok, _msg = self.office.focus_terminal(MINE)          # 今までの道（作業フォルダが分からない＝断る）へ行く
                self.assertFalse(ok)
                self.assertEqual(self.w.argvs(), [], "切ってあるのに tmux を呼んだ")
                self.assertFalse(self.front.exists(), "切ってあるのに前面化した")

    def test_setting_roundtrip_accepts_only_booleans(self):
        self.off()
        self.assertEqual(self.office.set_tmux_focus("true"), (False, "on must be true/false"))
        self.assertFalse(self.office.tmux_focus_enabled())
        self.assertEqual(self.office.set_tmux_focus(True), (True, True))
        self.assertTrue(self.office.tmux_focus_enabled())
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual((saved["tmuxFocus"], saved["tmuxBin"]), (True, str(self.w.bin)), "ほかの鍵を壊した")
        self.assertEqual(self.office.set_tmux_focus(False), (True, False))
        self.assertFalse(self.office.tmux_focus_enabled())


# 引き継いだ上の検査は、この組では回さない（設定を入れた状態の検査は TmuxFocusTest が回す）
for _name in [n for n in dir(TmuxFocusTest) if n.startswith("test_")]:
    setattr(TmuxFocusOffByDefaultTest, _name, None)

if __name__ == "__main__":
    unittest.main()
