# -*- coding: utf-8 -*-
"""場所の札の判定の読み手と口（R144-M3-S2b-1・正本= docs/session-identity.md 14 節・計画 3.1.1・3.1.6・3.1.7・3.4.2）。

  - source_procs.read_registry_live: 生きた登録簿の veto＝あるべき interactive の行の pid の <pid>.json だけ・procStart が ps の lstart と
    一致する項目だけ・登録簿の無い版は None（veto を使わない）
  - source_codex.read_locks: 書き手の印（lsof の実物の形＝tests/fixtures/live/lsof_marks.json の 6 通り・一致なしは終了コード 1・
    存在しないパスは渡さない〔渡すと標準エラー〕・複数の印・標準エラーは読めていない）・子は /usr/sbin/lsof・最小の環境
  - source_claude_bg.bg_live_sids: 裏のセッションの veto を roster（procStart つき）と jobs の記録から読む（U15 の記録された形）
  - office_pty.term_views・stopping_sessions: 全種類の生きた端末の控え・自分が閉じた子がまだ生きている会話
  - GET /api/term/verdict: loopback＋X-Office-Local・クエリは kind と session だけ・答えの鍵は決めた 7 つ（pid を返さない）・
    要求のたびに取り直す（I7）・here は照会の後にもう一度端末を見る（挟み撃ち）・office_json に載らない（I8）・読むだけ
本物の claude・codex・lsof・tmux は起こさない（読み手を差し替える）。一時 HOME。
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests" / "fixtures" / "live"
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
S0, S1 = ("0e0e0000-0000-4000-8000-%012d" % n for n in (1, 2))
THREAD = "00000901-0000-4000-8000-000000000901"
NO_PID = 2 ** 30 - 1          # 偽の行に使う pid（どの OS の pid の上限よりも大きい＝実在のプロセスに当たらない）
ENV = {"PATH": "/usr/bin:/bin", "HOME": tempfile.gettempdir(), "LANG": "C", "TERM": "xterm-256color"}
ANSWER_KEYS = {"answer", "action", "termId", "where", "status", "reason", "ageSec"}


def load_office():
    """一時 HOME（OFFICE_HOME）で常駐のモジュールを読む（読んだ後は環境を戻す＝ほかの試験の環境を変えない・_HOME は一時のまま）。"""
    tmp = tempfile.TemporaryDirectory(prefix="office_term_verdict_")
    saved = os.environ.get("OFFICE_HOME")
    os.environ["OFFICE_HOME"] = tmp.name
    try:
        spec = importlib.util.spec_from_file_location("office_server_term_verdict", ROOT / "server" / "office_server.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if saved is None:
            os.environ.pop("OFFICE_HOME", None)
        else:
            os.environ["OFFICE_HOME"] = saved
    return mod, tmp


office, _TMP = load_office()
si = office.session_identity
scb = office.source_claude_bg
sp = office.source_procs
sc = office.source_codex
pty = office.office_pty
oh = office.office_hosts


def text(name):
    return (LIVE / name).read_text(encoding="utf-8")


def row(pid, sid, status="idle"):
    return {"kind": "interactive", "pid": pid, "sessionId": sid, "startedAt": 978307200000, "status": status,
            "cwd": "/fixture/1", "name": "s-1"}


def get(path, headers=None, client="127.0.0.1"):
    """本物の Handler を、ソケットなしで 1 回呼ぶ（GET）→ (番号, 本文の dict か None)。"""
    h = office.Handler.__new__(office.Handler)
    h.path, h.command, h.request_version = path, "GET", "HTTP/1.1"
    h.requestline, h.client_address = f"GET {path} HTTP/1.1", (client, 50000)
    base = {"Host": "127.0.0.1:4780", "X-Office-Local": "1"}
    for k, v in (headers or {}).items():
        if v is None:
            base.pop(k, None)
        else:
            base[k] = v
    h.headers = base
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    h.do_GET()
    raw = h.wfile.getvalue()
    code = int(raw.split(b"\r\n", 1)[0].split()[1])
    body = raw.partition(b"\r\n\r\n")[2]
    try:
        return code, json.loads(body)
    except ValueError:
        return code, None


class RegistryLiveTest(unittest.TestCase):
    """3.1.6: 登録簿は veto だけ＝procStart が ps の lstart と一致する項目の sid（実物の形＝registry.json と ps.txt）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="registry_live_")
        self.home = Path(self.tmp.name)
        self.tree = sp.parse_ps(text("ps.txt"))
        self.entries = json.loads(text("registry.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, entries):
        base = self.home / ".claude" / "sessions"
        base.mkdir(parents=True, exist_ok=True)
        for e in entries:
            (base / ("%d.json" % e["pid"])).write_text(json.dumps(e), encoding="utf-8")
        return base

    def test_live_entries_only(self):
        self.assertIsNone(sp.read_registry_live(self.home, self.tree), "登録簿の無い版は None（veto を使わない）")
        base = self.write(self.entries)
        self.assertEqual(sp.read_registry_live(self.home, self.tree), frozenset(e["sessionId"] for e in self.entries))
        moved = dict(self.entries[0], procStart="Mon Jan  1 00:00:00 2001")
        self.write([moved])
        got = sp.read_registry_live(self.home, self.tree)
        self.assertNotIn(moved["sessionId"], got, "procStart の食い違う項目（pid の使い回し）を生きていると言った")
        self.assertEqual(len(got), len(self.entries) - 1)
        self.assertIsNone(sp.read_registry_live(self.home, None))
        (base / "100.json").write_text(json.dumps(dict(self.entries[1], pid=100, sessionId=S0)), encoding="utf-8")
        self.assertNotIn(S0, sp.read_registry_live(self.home, self.tree), "claude でない pid（zsh）の登録簿を開いた")

    def test_opens_only_pid_json_by_name(self):
        base = self.write(self.entries)
        key = base / ("%d.key" % self.entries[0]["pid"])
        key.write_text("SECRET", encoding="utf-8")
        opened = []
        real_open = os.open

        def spy(path, *a, **kw):
            opened.append(os.path.basename(str(path)))
            return real_open(path, *a, **kw)
        with patch.object(sp.os, "open", side_effect=spy):
            sp.read_registry_live(self.home, self.tree)
        self.assertTrue(opened)
        self.assertTrue(all(n.endswith(".json") and n[:-5].isdigit() for n in opened), opened)


class LocksTest(unittest.TestCase):
    """書き手の印（U9・lsof の実物の形）。子は差し替える（実物の lsof を起こさない）＝記録された回の (終了コード, 出力, 標準エラー) を返す。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="codex_locks_")
        self.home = Path(self.tmp.name)
        doc = json.loads(text("lsof_marks.json"))
        self.marks, self.cases = doc["marks"], {c["case"]: c for c in doc["cases"]}
        self.ids = {role: Path(path).stem for role, path in self.marks.items()}
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def mark(self, role):
        base = self.home / ".codex" / "thread-writer-locks"
        base.mkdir(parents=True, exist_ok=True)
        path = base / (self.ids[role] + ".lock")
        path.write_text("", encoding="utf-8")
        return os.path.realpath(str(path))

    def fake(self, case, rc=None):
        """記録された回の出力を、フィクスチャの印の名前 → この一時の印の実の道筋へ写して返す子。"""
        rec = self.cases[case]

        def run(argv, timeout, env, limit):
            self.calls.append({"argv": list(argv), "timeout": timeout, "env": dict(env), "limit": limit})
            out = rec["stdout"]
            for role, path in self.marks.items():
                real = os.path.realpath(str(self.home / ".codex" / "thread-writer-locks" / (self.ids[role] + ".lock")))
                out = out.replace(path, real)
            err = (rec["stderr_first"] + "\n").encode("utf-8") if rec["stderr_lines"] else b""
            return (rec["rc"] if rc is None else rc), out.encode("utf-8"), err, ""
        return run

    def read(self, case, *roles, rc=None):
        with patch.object(sc, "_run_lsof", side_effect=self.fake(case, rc)):
            return sc.read_locks(self.home, [self.ids[r] for r in roles])

    def test_recorded_shapes(self):
        held, held2, idle = self.mark("held"), self.mark("held2"), self.mark("idle")
        got = self.read("idle", "idle")
        self.assertEqual((got.ok, got.holders), (True, {self.ids["idle"]: ()}), "一致なし（終了コード 1・標準エラーなし）は持ち主なし")
        got = self.read("held", "held")
        self.assertEqual((got.ok, got.holders[self.ids["held"]], got.held_by_pid), (True, (157,), {157: (self.ids["held"],)}))
        got = self.read("held+idle", "held", "idle")
        self.assertEqual((got.ok, got.holders[self.ids["held"]], got.holders[self.ids["idle"]]), (True, (157,), ()),
                         "混ぜると終了コード 1 でも開いている物は出る＝1 を失敗にしない")
        got = self.read("held+held2", "held", "held2")
        self.assertEqual((got.holders[self.ids["held"]], got.holders[self.ids["held2"]]), ((157,), (157,)), "複数の印")
        self.assertEqual(got.held_by_pid, {157: (self.ids["held"], self.ids["held2"])})
        self.assertEqual(self.calls[-1]["argv"], list(sc.LSOF_ARGV) + sorted([held, held2]))
        self.assertEqual(self.calls[-1]["argv"][0], "/usr/sbin/lsof")
        self.assertLessEqual(set(self.calls[-1]["env"]), {"PATH", "LANG", "LC_ALL"}, "子の環境が最小でない")
        self.assertEqual(self.calls[-1]["timeout"], sc.LOCKS_TIMEOUT)
        self.assertIn(idle, self.calls[2]["argv"])

    def test_missing_marks_are_not_passed(self):
        """存在しないパスは lsof に渡さない（渡すと終了コード 1 と標準エラー＝「開いていない」と区別できない）。"""
        self.mark("held")
        got = self.read("held", "held", "missing")
        self.assertEqual((got.ok, got.holders[self.ids["missing"]], got.holders[self.ids["held"]]), (True, (), (157,)))
        self.assertFalse([a for a in self.calls[-1]["argv"] if self.ids["missing"] in a], "無い印を lsof に渡した")
        self.calls.clear()
        got = self.read("missing", "missing")
        self.assertEqual((got.ok, got.holders, self.calls), (True, {self.ids["missing"]: ()}, []), "無い印だけなら lsof を起こさない")

    def test_an_unreadable_folder_is_not_a_missing_mark(self):
        """見直し 1 回目: 印のフォルダを読めない（アクセス拒否）回を「印が無い」と取り違えない＝ok が偽・why=error・lsof を起こさない。
        「無い」は FileNotFoundError（無い）と NotADirectoryError（途中が通常のファイル）だけ。"""
        self.mark("held")
        base = self.home / ".codex" / "thread-writer-locks"
        os.chmod(base, 0)
        try:
            if os.access(str(base / (self.ids["held"] + ".lock")), os.F_OK):
                self.skipTest("アクセス拒否の効かない利用者（root など）")
            got = self.read("held", "held")
        finally:
            os.chmod(base, 0o700)
        self.assertEqual((got.ok, got.why, self.calls), (False, "error", []), "読めないフォルダの印を「無い」と言った")
        with patch.object(sc.os, "stat", side_effect=PermissionError(13, "Permission denied")):
            got = self.read("held", "held")
        self.assertEqual((got.ok, got.why, self.calls), (False, "error", []))
        flat = Path(self.tmp.name) / "flat"
        (flat / ".codex").mkdir(parents=True)
        (flat / ".codex" / "thread-writer-locks").write_text("", encoding="utf-8")   # 途中が通常のファイル＝印は無い
        with patch.object(sc, "_run_lsof", side_effect=self.fake("held")):
            got = sc.read_locks(flat, [self.ids["held"]])
        self.assertEqual((got.ok, got.why, got.holders, self.calls), (True, "", {self.ids["held"]: ()}, []))

    def test_stderr_and_failures_are_not_readable(self):
        self.mark("held")
        got = self.read("held+missing", "held")
        self.assertEqual((got.ok, got.why), (False, "stderr"), "存在する印だけを渡したのに出た標準エラー＝読めていない")
        self.assertEqual(self.read("held", "held", rc=2)[:2], (False, "exit"))
        with patch.object(sc, "_run_lsof", return_value=(None, b"", b"", "timeout")):
            self.assertEqual(sc.read_locks(self.home, [self.ids["held"]])[:2], (False, "timeout"))
        with patch.object(sc, "_run_lsof", side_effect=OSError("boom")):
            self.assertEqual(sc.read_locks(self.home, [self.ids["held"]])[:2], (False, "error"))
        self.calls.clear()
        for bad in ("../x", "a" * 65, "x y", ""):
            with self.subTest(bad=bad):
                got = sc.read_locks(self.home, [bad])
                self.assertEqual((got.ok, got.why), (False, "bad_id"))
        empty = sc.read_locks(self.home, [])
        self.assertEqual((empty.ok, empty.holders, empty.held_by_pid), (True, {}, {}))

    def test_parse_matches_the_probe_tool(self):
        """読み方は tools/probe_cli.parse_lsof_f0 と同じ（NUL で区切ったフィールド・p の後の n）。"""
        import probe_cli
        for case in self.cases.values():
            mine = sc.parse_lsof(case["stdout"])
            theirs = {}
            for pid, v in probe_cli.parse_lsof_f0(case["stdout"]).items():
                for n in v["n"]:
                    theirs.setdefault(n, set()).add(pid)
            self.assertEqual(mine, {k: tuple(sorted(v)) for k, v in theirs.items()})
        self.assertEqual(sc.parse_lsof(b"p12\0cx\0\nf3\0n/a b\0\npbad\0\nn/c\0\n"), {"/a b": (12,)})


class BgLiveSidsTest(unittest.TestCase):
    """裏のセッションの veto を roster（procStart つき）と jobs の記録から読む（U15 の記録された形）。"""

    def test_reads_roster_with_starts_and_working_jobs(self):
        import _live_recorded as recorded
        tree = sp.parse_ps(text("ps.txt"))
        bg = recorded.bg_session(tree, S0, state="working", pid_on_row=False)
        tree = sp.parse_ps(text("ps.txt") + "\n" + "\n".join(bg["lines"]))
        with tempfile.TemporaryDirectory(prefix="bg_live_") as tmp:
            home = Path(tmp)
            (home / ".claude" / "daemon").mkdir(parents=True)
            (home / ".claude" / "daemon" / "roster.json").write_text(json.dumps(
                {"proto": 1, "supervisorPid": bg["pids"]["daemon"], "updatedAt": 978307200000, "workers": {S0[:8]: bg["worker"]}}),
                encoding="utf-8")
            self.assertEqual(scb.bg_live_sids(home, tree, time.time()), frozenset({S0}))
            self.assertNotIn("procStart", json.dumps(scb.parse_roster(json.loads(
                (home / ".claude" / "daemon" / "roster.json").read_text(encoding="utf-8")))), "既定の roster の読みは今のまま")
            self.assertEqual(scb.bg_live_sids(home, None, time.time()), frozenset(), "木の無い回に worker を生きていると言った")
            job = home / ".claude" / "jobs" / S0[:8]
            job.mkdir(parents=True)
            now = time.time()
            (job / "state.json").write_text(json.dumps({"state": "working", "sessionId": S1, "resumeSessionId": "",
                                                        "updatedAt": now - 1, "daemonShort": S0[:8]}), encoding="utf-8")
            self.assertEqual(scb.bg_live_sids(home, None, now), frozenset({S1}))
            self.assertEqual(scb.bg_live_sids(home / "nothing", tree, now), frozenset())


class PtyViewsTest(unittest.TestCase):
    def setUp(self):
        pty.close_all()
        self.addCleanup(pty.close_all)

    def test_term_views_cover_every_live_kind(self):
        a, _ = pty.open_term(["/bin/sleep", "30"], env=ENV, kind="claude", session=S0, linked=True)
        b, _ = pty.open_term(["/bin/sleep", "30"], env=ENV, kind="shell", session=None)
        c, _ = pty.open_term(["/bin/sleep", "30"], env=ENV, kind="codex", session=None)
        views = {v["id"]: v for v in pty.term_views()}
        self.assertEqual({views[t.id]["kind"] for t in (a, b, c)}, {"claude", "shell", "codex"})
        self.assertEqual(views[a.id]["pid"], a.proc.pid)
        c.proc.kill()
        c.proc.wait(5)
        self.assertNotIn(c.id, {v["id"] for v in pty.term_views()}, "子の終わった端末を控えに入れた")

    def test_stopping_sessions_while_closing(self):
        """自分が閉じた子がまだ生きている間はその会話を stopping に数える（閉じたばかりの会話を free と言わない）・回収の後は外す。"""
        term, why = pty.open_term(["/bin/sh", "-c", "trap '' HUP; sleep 30"], env=ENV, kind="claude", session=S1, linked=True)
        self.assertIsNotNone(term, why)
        time.sleep(0.3)                                   # sh が trap を張るまで
        closer = threading.Thread(target=pty.close, args=(term.id,))
        seen = set()
        closer.start()
        while closer.is_alive():
            seen |= pty.stopping_sessions()
            time.sleep(0.05)
        closer.join()
        self.assertIn(S1, seen, "閉じている途中（SIGHUP を無視して 1 秒）の会話を stopping に数えない")
        self.assertEqual(pty.stopping_sessions(), frozenset(), "回収の後も stopping に残した")
        self.assertEqual(pty._STOPPING, {})


class VerdictApiTest(unittest.TestCase):
    """GET /api/term/verdict（読み取りだけ・pid を返さない・要求のたびに取り直す・office_json に載らない）。"""

    def setUp(self):
        pty.close_all()
        self.addCleanup(pty.close_all)
        self.calls = {"live": [], "hosts": []}
        self.result = {"live": scb.parse_live(json.dumps([]), at=time.monotonic()),
                       "tree": sp.parse_ps(""), "hosts": oh.Hosts(True, time.monotonic(), {}, {}, frozenset())}

        def fake_live(bin_, env, timeout=5.0, max_age=None, newer_than=None):
            self.calls["live"].append({"timeout": timeout, "max_age": max_age, "newer_than": newer_than})
            return self.result["live"]._replace(at=time.monotonic())

        def fake_hosts(max_age=None, newer_than=None):
            self.calls["hosts"].append({"max_age": max_age, "newer_than": newer_than})
            return self.result["hosts"]
        for target, name, value in ((scb, "read_live", fake_live), (oh, "snapshot", fake_hosts),
                                    (sp, "read_tree", lambda timeout=1.0: self.result["tree"])):
            p = patch.object(target, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)

    def open(self, kind="claude", session=S0):
        term, why = pty.open_term(["/bin/sleep", "30"], env=ENV, kind=kind, session=session, linked=kind == "claude")
        self.assertIsNotNone(term, why)
        return term

    def test_gate_and_query(self):
        url = "/api/term/verdict?kind=claude&session=" + S0
        self.assertEqual(get(url, {"X-Office-Local": None})[0], 403, "CSRF の印なしで答えた")
        self.assertEqual(get(url, client="10.0.0.2")[0], 403, "loopback でない所へ答えた")
        self.assertEqual(get(url, {"Origin": "http://evil.example"})[0], 403)
        for q in ("kind=claude", "session=" + S0, "kind=claude&session=%s&x=1" % S0, "kind=claude&kind=codex&session=" + S0,
                  "kind=shell&session=" + S0, "kind=claude&session=../x", "kind=claude&session=" + "a" * 65,
                  "kind=claude&session=", "kind=claude&session=a%0A"):
            with self.subTest(q=q):
                self.assertEqual(get("/api/term/verdict?" + q)[0], 400)
        self.assertEqual(self.calls["live"], [], "断る要求で照会した")

    def test_here_answer_has_no_pid(self):
        term = self.open()
        self.result["live"] = scb.parse_live(json.dumps([row(term.proc.pid, S0, "busy")]), at=time.monotonic())
        code, body = get("/api/term/verdict?kind=claude&session=" + S0)
        self.assertEqual(code, 200)
        self.assertEqual(set(body), ANSWER_KEYS, "答えの鍵が決めた物と違う（pid・argv・cwd・地図の鍵を載せない）")
        self.assertEqual((body["answer"], body["action"], body["termId"], body["status"], body["where"], body["reason"]),
                         ("here", "none", term.id, "busy", "", ""))
        self.assertIsInstance(body["ageSec"], int)
        self.assertNotIn(term.proc.pid, [v for v in body.values() if isinstance(v, int)], "pid を返した")
        self.assertNotIn("pid", json.dumps(body))

    def test_elsewhere_hosted_and_free(self):
        self.result["live"] = scb.parse_live(json.dumps([row(NO_PID, S0)]), at=time.monotonic())
        self.result["tree"] = sp.parse_ps("%5d %5d %-8s %s     %s" % (NO_PID, 1, "??", "Mon Jan  1 00:00:00 2001", "/x/node x"))
        code, body = get("/api/term/verdict?kind=claude&session=" + S0)
        self.assertEqual((code, body["answer"], body["where"], body["termId"]), (200, "elsewhere", "other", None))
        host = oh.HostRow("tmux", "tmux:aioffice:700:1700000000:%1", "aioffice", True, True, "@1", "%1", (80, 24))
        self.result["hosts"] = oh.Hosts(True, time.monotonic(), {S0: host}, {}, frozenset())
        code, body = get("/api/term/verdict?kind=claude&session=" + S0)
        self.assertEqual((body["answer"], body["where"]), ("hosted", ""))
        self.assertNotIn("tmux:", json.dumps(body), "地図の鍵（サーバーの pid を含む）を返した")
        free = get("/api/term/verdict?kind=claude&session=" + S1)[1]
        self.assertEqual((free["answer"], free["action"]), ("free", "none"), "S2b-1 で action に resume を出した（続きから開くは S2b-2）")

    def test_each_request_queries_again(self):
        """I7: 判定は要求のたびに取り直す（一覧は newer_than＝要求の時刻・使い回しの max_age なし・地図も同じ時刻で引き直す）。"""
        for _ in range(2):
            self.assertEqual(get("/api/term/verdict?kind=claude&session=" + S0)[0], 200)
        live, hosts = self.calls["live"], self.calls["hosts"]
        self.assertEqual(len(live), 2)
        self.assertTrue(all(c["max_age"] is None and isinstance(c["newer_than"], float) for c in live))
        self.assertLess(live[0]["newer_than"], live[1]["newer_than"])
        self.assertEqual([c["newer_than"] for c in hosts], [c["newer_than"] for c in live], "地図を要求の時刻で引き直さない")
        self.assertTrue(all(c["max_age"] is None for c in hosts))
        self.assertEqual(live[0]["timeout"], office.TERM_VERDICT_TIMEOUT)

    def test_here_is_checked_again_after_the_query(self):
        """挟み撃ちの後ろ側: 照会の後に端末の子が替わった（終わった）なら here と言わない（unknown/query）。"""
        term = self.open()
        self.result["live"] = scb.parse_live(json.dumps([row(term.proc.pid, S0)]), at=time.monotonic())
        real = pty.term_views
        state = {"n": 0}

        def views():
            state["n"] += 1
            got = real()
            return got if state["n"] == 1 else [dict(v, pid=v["pid"] + 1) for v in got]
        with patch.object(pty, "term_views", side_effect=views):
            body = get("/api/term/verdict?kind=claude&session=" + S0)[1]
        self.assertEqual((body["answer"], body["reason"], body["termId"]), ("unknown", "query", None))

    def test_codex_reads_the_writer_mark(self):
        base = Path(office._HOME) / ".codex" / "thread-writer-locks"
        base.mkdir(parents=True, exist_ok=True)
        mark = base / (THREAD + ".lock")
        self.addCleanup(lambda: mark.exists() and mark.unlink())
        seen = []

        def lsof(argv, timeout, env, limit):
            seen.append(list(argv))
            return 0, ("p%d\0cx\0\nf3\0n%s\0\n" % (NO_PID, os.path.realpath(str(mark)))).encode("utf-8"), b"", ""
        self.result["tree"] = sp.parse_ps("%5d %5d %-8s %s     %s" % (NO_PID, 1, "??", "Mon Jan  1 00:00:00 2001",
                                                                       "/x/codex exec --json"))
        with patch.object(sc, "_run_lsof", side_effect=lsof):
            body = get("/api/term/verdict?kind=codex&session=cx-" + THREAD)[1]
            self.assertEqual((body["answer"], seen), ("free", []), "印の無い回に lsof を起こした・free と言わない")
            mark.write_text("", encoding="utf-8")
            body = get("/api/term/verdict?kind=codex&session=cx-" + THREAD)[1]
        self.assertEqual((body["answer"], body["where"]), ("elsewhere", "exec"))
        self.assertEqual(len(seen), 1, "印のある回に lsof を起こさない")
        self.assertEqual(seen[0][-1], os.path.realpath(str(mark)), "印は実の道筋で照らす")
        self.assertEqual(self.calls["live"], [], "Codex の判定で claude の一覧を照会した")

    def test_reads_only_and_never_reaches_office_json(self):
        """I8: 判定は office_json（中継へ行く元）に載らない・状態をファイルに書かない（読み取りだけ）。"""
        home = Path(office._HOME)

        def files():
            return sorted(str(p.relative_to(home)) for p in home.rglob("*"))
        with patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "0", "OFFICE_SOURCES_CODEX": "0"}):
            before = json.loads(json.dumps(office.office_json(), ensure_ascii=False))
            listing = files()
            self.assertEqual(get("/api/term/verdict?kind=claude&session=" + S0)[0], 200)
            self.assertEqual(files(), listing, "判定がファイルを書いた")
            after = json.loads(json.dumps(office.office_json(), ensure_ascii=False))

        def walk(obj, keys, shapes):
            if isinstance(obj, dict):
                keys.update(obj)
                shapes.append(frozenset(obj))
                for v in obj.values():
                    walk(v, keys, shapes)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v, keys, shapes)
            return keys, shapes
        keys_before, _ = walk(before, set(), [])
        keys_after, shapes = walk(after, set(), [])
        self.assertEqual(keys_after, keys_before, "判定の後に office_json の鍵が増えた")
        self.assertFalse(any(ANSWER_KEYS <= s for s in shapes), "判定の答えの形が office_json に載った")
        self.assertNotIn("termId", keys_after)

    def test_a_broken_reader_is_an_unknown_answer(self):
        with patch.object(si, "verdict", side_effect=RuntimeError("x")):
            code, body = get("/api/term/verdict?kind=claude&session=" + S0)
        self.assertEqual((code, body["answer"], body["reason"], body["action"]), (200, "unknown", "query", "none"))


if __name__ == "__main__":
    unittest.main()
