# -*- coding: utf-8 -*-
"""R144-M3-S1b: tools/identity_gate.py の --snapshot（配備の前後の比較）と --mismatch（門 G2 の f）。正本= docs/session-identity.md 12 節。

  ① 席の区分・あなたの番・散歩してよい人は画面の純関数（ui/core/world.js の zoneOf・needsAttention、ui/core/life.js の canStroll）と
     同じ答え（node で画面の関数そのものと照らす＝写しがずれたら赤）
  ② timeline の waiting の区間の合計秒（読むだけ・直近 1 時間と 24 時間・開いた区間は最後の state の記録まで・Claude と全員）
  ③ --snapshot は件数だけ（名前・パス・会話の id を出さない）・常駐の口は X-Office-Local つきの GET 1 回・読めない所があれば 2
  ④ --mismatch は「動いている／止まっている」が逆の行だけ・出すのは番号と sid の先頭 8 字と 2 つの語・2 本以下で 0／3 本以上で 1／
     測れなければ 2
CLI は起こさない（一覧は --agents のフィクスチャ）。HOME は使い捨て（OFFICE_HOME）。
"""
import http.server
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "identity_gate.py"
FX = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server"))
import identity_gate as ig  # noqa: E402
import office_timeline  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402

NOW = 1_800_000_000.0
SECRET = ["ひみつの企画", "/Users/someone/project/secret-app", "please refactor the billing module", "s1b-agents-name"]


def person(**over):
    base = {"session": "sess-snap-0001", "projectId": "p", "name": "ひみつの企画", "title": "please refactor the billing module",
            "cwd": "/Users/someone/project/secret-app", "state": "working", "kind": "tool", "age": 5, "minions": 0,
            "attention": False, "approvalMin": 0, "question": "", "stuckTool": "", "vendor": "claude"}
    base.update(over)
    return base


def roster():
    """区分と散歩の場合を 1 件ずつ（attention が無い行は承認まち・質問で決まる）。"""
    rows = [
        person(), person(state="working", minions=2), person(state="resting"), person(attention=True, state="waiting"),
        person(approvalMin=3), person(question="どちら？"), person(external={"site": "mini"}), person(external={}),
        person(state="waiting", kind="said", age=120), person(state="waiting", kind="said", age=30),
        person(state="waiting", kind="tool", age=120), person(state="waiting", kind="think", age=120),
        person(state="waiting", kind="said", age=120, stuckTool="実行中 x"), person(state="waiting", kind="said", age="120"),
        person(state="", kind="", age=500), person(state="waiting", kind="said", age=200, attention=False, approvalMin=5),
        person(minions="3"), person(state="waiting", kind="said", age=float("nan")),
    ]
    for p in rows:
        if p.get("attention") is False and (p.get("approvalMin") or p.get("question")) and p is not rows[15]:
            del p["attention"]                       # 真偽の attention が無い行（needsAttention の後ろの枝）
    return rows


def office(people=None, employees=None):
    emps = employees if employees is not None else [person(session="e%d" % i, state=s, vendor=v) for i, (s, v) in enumerate(
        [("working", "claude"), ("waiting", "claude"), ("resting", "claude"), ("waiting", "codex"), ("idle", "claude")])]
    return {"employees": emps, "roster": roster() if people is None else people,
            "sources": {"claude": {"fg": 3, "bg": 1, "agentsCli": True}}}


class SnapshotCountsTest(unittest.TestCase):
    def test_counts_are_numbers_only(self):
        snap = ig.snapshot_counts(office())
        self.assertEqual((snap["employees"], snap["claude"], snap["people"]), (5, 4, 18))
        self.assertEqual(snap["states"], {"working": 1, "waiting": 2, "resting": 1, "other": 1})
        self.assertEqual(snap["statesClaude"], {"working": 1, "waiting": 1, "resting": 1, "other": 1})
        self.assertEqual((snap["bg"], snap["agentsCli"]), (1, True))
        self.assertEqual(sum(snap["zones"].values()), 18)
        for bit in SECRET:
            self.assertNotIn(bit, json.dumps(snap, ensure_ascii=False))

    def test_zone_and_stroll_rules(self):
        rows = roster()
        zones = [ig.zone_of(p) for p in rows]
        self.assertEqual(zones[:8], ["desk", "meeting", "lounge", "queue", "queue", "queue", "external", "external"])
        self.assertEqual([ig.can_stroll(p) for p in rows[8:14]], [True, False, False, False, False, True])
        self.assertEqual((zones[15], ig.can_stroll(rows[15])), ("desk", True))          # 真偽の attention が勝つ
        self.assertEqual((zones[16], ig.can_stroll(rows[17])), ("meeting", False))       # 数の字の minions・NaN の age
        self.assertFalse(ig.can_stroll(rows[14]))                                        # state が空＝idle

    def test_roster_falls_back_to_employees_like_build_world(self):
        emps = [person(session="x", state="resting"), person(session="y", attention=True)]
        snap = ig.snapshot_counts({"employees": emps, "roster": [], "sources": {"claude": {"bg": 0, "agentsCli": True}}})
        self.assertEqual((snap["people"], snap["zones"]["lounge"], snap["zones"]["queue"], snap["attention"]), (2, 1, 1, 1))
        self.assertEqual(snap["problems"], [])
        broken = ig.snapshot_counts({"employees": "x", "roster": [1, None], "sources": []})
        self.assertEqual((broken["employees"], broken["people"], broken["bg"], broken["agentsCli"]), (0, 0, None, None))

    def test_huge_numbers_are_counted_like_the_screen(self):
        """差し戻し 2 の 9: float に入らない巨大な整数でも例外で止めない（JS と同じく ±無限大＝その値だけの扱いで、ほかの行は数え続ける）。"""
        huge = 10 ** 400
        self.assertEqual((ig._num(huge), ig._num(-huge), ig._num(str(huge))), (math.inf, -math.inf, math.inf))
        self.assertIs(ig._truthy(huge), True)
        rows = [person(minions=huge), person(state="waiting", kind="said", age=huge),
                dict(person(approvalMin=huge), attention=None), person(state="waiting", kind="said", age=120)]
        snap = ig.snapshot_counts({"employees": rows, "roster": rows, "sources": {"claude": {"bg": huge, "agentsCli": True}}})
        self.assertEqual((snap["zones"]["meeting"], snap["zones"]["queue"], snap["strolling"], snap["people"]), (1, 1, 1, 4))
        self.assertEqual((snap["bg"], snap["problems"]), (huge, []))

    def test_broken_shapes_are_named_and_empty_arrays_are_zero(self):
        """差し戻し 1 の 4: 必須の配列と値が無い・型が違う・要素が辞書でない所は、閉じた名前で problems に並べる（読めた分は数える・
        例外を出さない）。正当な空の配列は 0 件（problems に入れない）。"""
        cases = (({}, ["employees", "roster", "sources"]),
                 ({"employees": 5, "roster": "x", "sources": []}, ["employees", "roster", "sources"]),
                 ({"employees": [1, {"state": "working"}], "roster": [], "sources": {"claude": {}}},
                  ["employees[]", "sources.claude.bg", "sources.claude.agentsCli"]),
                 ({"employees": [], "roster": [None], "sources": {"claude": {"bg": True, "agentsCli": "yes"}}},
                  ["roster[]", "sources.claude.bg", "sources.claude.agentsCli"]),
                 ({"employees": [], "roster": [], "sources": {"codex": {}}}, ["sources.claude"]),
                 ({"employees": [], "roster": [], "sources": {"claude": {"bg": -1, "agentsCli": False}}}, ["sources.claude.bg"]))
        for doc, problems in cases:
            with self.subTest(doc=doc):
                self.assertEqual(ig.snapshot_counts(doc)["problems"], problems)
        snap = ig.snapshot_counts({"employees": [1, {"state": "working", "vendor": "claude"}], "roster": [], "sources": {}})
        self.assertEqual((snap["employees"], snap["states"]["working"], snap["people"]), (1, 1, 1))      # 読めた分は数える
        empty = ig.snapshot_counts({"employees": [], "roster": [], "sources": {"claude": {"bg": 0, "agentsCli": False}}})
        self.assertEqual((empty["employees"], empty["people"], empty["bg"], empty["agentsCli"], empty["problems"]),
                         (0, 0, 0, False, []))

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_same_answers_as_the_screen_functions(self):
        """写し（zone_of・needs_attention・can_stroll）と画面の関数そのもの（buildWorld の zone と attention・canStroll）が同じ数を出す。"""
        script = """
import { buildWorld } from %s;
import { canStroll } from %s;
const out = [];
for (const office of JSON.parse(process.argv[1])) {
  const w = buildWorld(office);
  const zones = { desk: 0, meeting: 0, lounge: 0, queue: 0, external: 0 };
  for (const a of w.agents) zones[a.zone] += 1;
  out.push({ zones, attention: w.agents.filter((a) => a.attention).length,
             strolling: w.agents.filter((a) => canStroll(a)).length, people: w.agents.length });
}
console.log(JSON.stringify(out));
""" % (json.dumps((ROOT / "ui" / "core" / "world.js").as_uri()), json.dumps((ROOT / "ui" / "core" / "life.js").as_uri()))
        huge = 10 ** 400                                                     # JSON.parse は Infinity に読む（差し戻し 2 の 9）
        cases = [office(), office(people=[]), office(people=[], employees=[person(state="waiting", kind="said", age=99)]),
                 office(people=[person(minions=huge), person(state="waiting", kind="said", age=huge),
                                dict(person(approvalMin=huge), attention=None)])]
        rows = [json.loads(json.dumps(c).replace("NaN", "null")) for c in cases]   # JSON に NaN は載らない
        res = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(rows, ensure_ascii=False)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        got = json.loads(res.stdout)
        self.assertEqual(len(got), len(rows))
        self.assertEqual(got[0]["people"], 18)                                       # 前提: 画面の側も全員を数えた
        for screen, case in zip(got, rows):
            snap = ig.snapshot_counts(case)
            self.assertEqual({"zones": snap["zones"], "attention": snap["attention"], "strolling": snap["strolling"],
                              "people": snap["people"]}, screen)


def make_timeline(path, now):
    """本物の timeline の形（office_timeline の _SCHEMA）で waiting の区間を置く。"""
    with closing(sqlite3.connect(path)) as db:
        db.executescript(office_timeline._SCHEMA)
        db.executemany("INSERT INTO sessions(sid, vendor) VALUES (?, ?)", [("a", "claude"), ("b", "codex")])
        db.executemany("INSERT INTO spans(sid, kind, label, start, end, day) VALUES (?, ?, ?, ?, ?, 'd')", [
            ("a", "state", "waiting", now - 1800, now - 600),       # 1 時間・24 時間とも 1200 秒
            ("a", "state", "waiting", now - 90000, now - 86000),    # 24 時間の窓に 400 秒だけ入る
            ("b", "state", "waiting", now - 300, None),             # 開いた区間＝最後の state の記録（now−100）まで 200 秒
            ("a", "state", "working", now - 500, None),             # waiting でない
            ("a", "ask", "waiting", now - 500, None),               # state の区間でない
            ("a", "state", "waiting", now - 200000, now - 100000),  # 窓の外
        ])
        db.execute("INSERT INTO meta VALUES ('states_at', ?)", (str(now - 100),))
        db.commit()


class TimelineWaitingTest(unittest.TestCase):
    def test_sums_by_window_and_vendor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "office_timeline.sqlite"
            make_timeline(path, NOW)
            before = path.read_bytes()
            got = ig.timeline_waiting(path, NOW)
            self.assertEqual(got, {"1h": {"all": 1400, "claude": 1200}, "24h": {"all": 1800, "claude": 1600}})
            self.assertEqual(path.read_bytes(), before)                     # 読むだけ
            self.assertIsNone(ig.timeline_waiting(Path(tmp) / "missing.sqlite", NOW))
            (Path(tmp) / "broken.sqlite").write_bytes(b"not a database")
            self.assertIsNone(ig.timeline_waiting(Path(tmp) / "broken.sqlite", NOW))

    def test_existence_check_errors_are_unreadable(self):
        """差し戻し 2 の 5: 在るかの確かめ（is_file）も同じ例外の扱いの中＝親のフォルダを辿れない（Python 3.9 の is_file は
        PermissionError を出す）回も、timeline だけ読めない（office の数は出して終了 2・traceback にしない）。"""
        path = Path("/fixture/unreachable/.claude/office_timeline.sqlite")
        with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
            self.assertIsNone(ig.timeline_waiting(path, NOW))
            rc, snap = ig.snapshot(office(), path, NOW)
        self.assertEqual((rc, snap["waitingSec"]), (2, None))
        self.assertEqual(snap["office"]["problems"], [])

    def test_two_reads_share_one_read_transaction(self):
        """差し戻し 2 の 11: 最後に state を書いた時刻と区間の 2 つの読みは 1 つの読み取りのトランザクションの中
        （間に常駐の書き込みが入っても、どの時点の台帳とも合わない合計を出さない）。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "office_timeline.sqlite"
            make_timeline(path, NOW)
            real = sqlite3.connect
            seen = []

            def spy(*args, **kwargs):
                db = real(*args, **kwargs)
                db.set_trace_callback(seen.append)
                return db
            with mock.patch.object(ig.sqlite3, "connect", side_effect=spy):
                got = ig.timeline_waiting(path, NOW)
        self.assertEqual(got["1h"], {"all": 1400, "claude": 1200})
        self.assertEqual([s.split()[0].upper() for s in seen], ["BEGIN", "SELECT", "SELECT", "COMMIT"])


class ReadErrorsTest(unittest.TestCase):
    def test_deep_json_is_unreadable_not_a_crash(self):
        """差し戻し 2 の 8: JSON の読み（保存した office_json・常駐の応答）の RecursionError は「office だけ読めない」（None）。"""
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "office.json"
            saved.write_text(json.dumps(office()), encoding="utf-8")
            _Office.body, _Office.seen = json.dumps(office()).encode("utf-8"), []
            server = http.server.HTTPServer(("127.0.0.1", 0), _Office)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertIsNotNone(ig.read_office_file(saved))                # 前提: 読めば読める
                self.assertIsNotNone(ig.fetch_office(server.server_address[1]))
                with mock.patch.object(ig.json, "loads", side_effect=RecursionError("deep")):
                    self.assertIsNone(ig.read_office_file(saved))
                    self.assertIsNone(ig.fetch_office(server.server_address[1]))
            finally:
                server.shutdown()
                server.server_close()

    def test_deep_agents_list_is_unmeasurable_not_a_crash(self):
        """差し戻し 2 の 8: 読み取り済みの一覧（--agents-file）の RecursionError も「一覧を読めない」＝食い違いは測れない（終了 2）。"""
        with tempfile.TemporaryDirectory() as tmp:
            listing = Path(tmp) / "agents.json"
            listing.write_text(json.dumps([{"kind": "interactive", "pid": 11, "sessionId": "s-a", "startedAt": 1,
                                            "status": "busy"}]), encoding="utf-8")
            rows, ok, positions = ig.read_rows(listing)                         # 前提: 読めば読める
            self.assertEqual(([r.sid for r in rows], ok, positions), (["s-a"], True, [1]))
            with mock.patch.object(ig.json, "loads", side_effect=RecursionError("deep")):
                self.assertEqual(ig.read_rows(listing), ((), False, []))
                self.assertEqual(ig.mismatch_report(NOW, listing), (2, 0, [], 0, False))


class _Office(http.server.BaseHTTPRequestHandler):
    body = b"{}"
    seen = []

    def do_GET(self):
        type(self).seen.append((self.path, self.headers.get("X-Office-Local")))
        ok = self.headers.get("X-Office-Local") == "1"
        data = type(self).body if ok else b'{"error": "csrf"}'
        self.send_response(200 if ok else 403)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class _CutOff(http.server.BaseHTTPRequestHandler):
    """Content-Length より短く書いて閉じる（読み手には途中で切れた応答＝http.client.IncompleteRead）。"""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b'{"employees": [')
        self.wfile.flush()

    def log_message(self, *args):
        pass


class SnapshotToolTest(unittest.TestCase):
    def run_tool(self, home, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OFFICE_", "RELAY_"))}
        env.update(OFFICE_HOME=str(home), HOME=str(home))
        return subprocess.run([sys.executable, str(TOOL), "--now", str(NOW), *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_file_and_daemon_sources_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            saved = home / "office.json"
            saved.write_text(json.dumps(office(), ensure_ascii=False), encoding="utf-8")
            no_timeline = self.run_tool(home, "--snapshot", "--office", str(saved), "--json")
            self.assertEqual(no_timeline.returncode, 2, no_timeline.stderr)              # timeline が無い＝読めない所がある
            self.assertIsNone(json.loads(no_timeline.stdout)["waitingSec"])
            (home / ".claude").mkdir()
            make_timeline(home / ig.TIMELINE_DB, NOW)
            done = self.run_tool(home, "--snapshot", "--office", str(saved), "--json")
            self.assertEqual(done.returncode, 0, done.stderr)
            doc = json.loads(done.stdout)
            self.assertEqual(doc["office"], ig.snapshot_counts(office()))
            self.assertEqual(doc["waitingSec"]["1h"], {"all": 1400, "claude": 1200})
            human = self.run_tool(home, "--snapshot", "--office", str(saved))
            self.assertEqual(human.returncode, 0)
            self.assertIn("席の区分: desk", human.stdout)
            self.assertIn("timeline の waiting（直近 24h）: 全員 1800 秒・Claude 1600 秒", human.stdout)
            for text in (done.stdout, human.stdout):
                for bit in SECRET + ["sess-snap-0001"]:
                    self.assertNotIn(bit, text)
            # 常駐の口: GET /api/office を X-Office-Local つきで 1 回
            _Office.body, _Office.seen = json.dumps(office(), ensure_ascii=False).encode("utf-8"), []
            server = http.server.HTTPServer(("127.0.0.1", 0), _Office)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                live = self.run_tool(home, "--snapshot", "--port", str(server.server_address[1]), "--json")
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(live.returncode, 0, live.stderr)
            self.assertEqual(json.loads(live.stdout)["office"], ig.snapshot_counts(office()))
            self.assertEqual(_Office.seen, [("/api/office", "1")])
            # 常駐が居ない＝読めない（数は出さず 2）
            gone = self.run_tool(home, "--snapshot", "--port", str(server.server_address[1]), "--json")
            self.assertEqual(gone.returncode, 2)
            self.assertIsNone(json.loads(gone.stdout)["office"])

    def test_broken_office_file_exits_2_without_a_traceback(self):
        """差し戻し 1 の 4: 形の崩れた office_json は読めた分を出して 2（例外で落ちない）。正当な空の office_json は 0。"""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude").mkdir()
            make_timeline(home / ig.TIMELINE_DB, NOW)
            saved = home / "office.json"
            for doc in ({}, {"employees": 5, "roster": "x", "sources": []}):
                saved.write_text(json.dumps(doc), encoding="utf-8")
                for extra in ((), ("--json",)):
                    with self.subTest(doc=doc, extra=extra):
                        got = self.run_tool(home, "--snapshot", "--office", str(saved), *extra)
                        self.assertEqual(got.returncode, 2, got.stderr)
                        self.assertNotIn("Traceback", got.stderr)
            self.assertIn("形が崩れている所", self.run_tool(home, "--snapshot", "--office", str(saved)).stdout)
            saved.write_text(json.dumps({"employees": [], "roster": [],
                                         "sources": {"claude": {"fg": 0, "bg": 0, "agentsCli": False}}}), encoding="utf-8")
            empty = self.run_tool(home, "--snapshot", "--office", str(saved), "--json")
            self.assertEqual(empty.returncode, 0, empty.stderr)
            self.assertEqual(json.loads(empty.stdout)["office"]["problems"], [])

    def test_cut_off_response_is_unreadable_not_a_crash(self):
        """差し戻し 1 の 5: 途中で切れた応答（http.client.IncompleteRead）は「読めない」＝timeline の集計は出して 2（traceback なし）。"""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude").mkdir()
            make_timeline(home / ig.TIMELINE_DB, NOW)
            server = http.server.HTTPServer(("127.0.0.1", 0), _CutOff)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                got = self.run_tool(home, "--snapshot", "--port", str(server.server_address[1]), "--json")
                human = self.run_tool(home, "--snapshot", "--port", str(server.server_address[1]))
            finally:
                server.shutdown()
                server.server_close()
        self.assertEqual(got.returncode, 2, got.stderr)
        self.assertNotIn("Traceback", got.stderr + human.stderr)
        doc = json.loads(got.stdout)
        self.assertIsNone(doc["office"])
        self.assertEqual(doc["waitingSec"]["1h"], {"all": 1400, "claude": 1200})
        self.assertEqual(human.returncode, 2)
        self.assertIn("office_json を読めない", human.stdout)


class MismatchTest(unittest.TestCase):
    SIDS = ["aaaaaaa%d-0000-4000-8000-00000000000%d" % (i, i) for i in range(1, 8)]

    def test_pure_rule(self):
        """逆の行だけ・一覧の順。印は uuid の形の id だけ先頭 8 字、形の破れた短い id は丸ごと出さず row-<一覧の中の番号>（差し戻し 1 の 2）。"""
        uid = "0000abcd-0000-4000-8000-000000000001"
        rows = [scb.Row(1, "s-busy", "interactive", "busy", "", 1.0, "/x", "n"),
                scb.Row(2, "s-idle", "interactive", "idle", "", 1.0, "/x", "n"),
                scb.Row(3, "s-wait", "interactive", "waiting", "input needed", 1.0, "/x", "n"),
                scb.Row(4, "s-shell", "interactive", "shell", "", 1.0, "/x", "n"),
                scb.Row(5, "s-none", "interactive", "busy", "", 1.0, "/x", "n"),
                scb.Row(6, uid, "interactive", "busy", "", 1.0, "/x", "n")]
        states = {"s-busy": "waiting", "s-idle": "working", "s-wait": "resting", "s-shell": "working", uid: "resting"}
        self.assertEqual(ig.mismatches(rows, states),
                         (4, [("row-1", "busy", "waiting"), ("row-2", "idle", "working"), ("0000abcd", "busy", "resting")], 0))
        self.assertEqual(ig.mismatches(rows, {"s-busy": "working", "s-idle": "resting"}), (2, [], 0))
        for sid, n, want in (("abc", 7, "row-7"), ("", 2, "row-2"), ("s-busy-0000-4000", 3, "row-3"), (uid, 1, "0000abcd"),
                             (uid.upper(), 9, uid.upper()[:8])):
            self.assertEqual(ig.row_label(sid, n), want)
        # 差し戻し 2 の 10: 番号は一覧の中の元の位置（parse_live が落とした行も数える）
        self.assertEqual(ig.mismatches(rows, states, [3, 5, 6, 7, 8, 10])[1][:2],
                         [("row-3", "busy", "waiting"), ("row-5", "idle", "working")])

    BG_SHELL = "/bin/zsh -c source /h/.claude/shell-snapshots/snapshot-zsh-1-x.sh 2>/dev/null || true && eval 'sleep 600'"

    def ps_text(self, lines):
        lstart = "Mon Jan  1 00:00:00 2001"
        return "\n".join("%5d %5d %-8s %s     %s" % (pid, ppid, tty, lstart, args) for pid, ppid, tty, args in lines)

    def test_background_shell_rows_are_set_aside(self):
        """G2(f) の直し（11/24 の本番）: ターンの後に裏で Bash の道具のシェルが動いている会話は、一覧は busy・transcript は止まっている
        ＝どちらも正しい。その組だけ照らさずに aside へ数える。印は「pid の直の子のシェル・引数に shell-snapshots」。"""
        rows = [scb.Row(11, "s-bg", "interactive", "busy", "", 1.0, "/x", "n"),       # 裏のシェル・transcript は止まっている → 外す
                scb.Row(12, "s-hook", "interactive", "busy", "", 1.0, "/x", "n"),     # 子は受信待ちの hook だけ → 逆に数える
                scb.Row(13, "s-idle", "interactive", "idle", "", 1.0, "/x", "n"),     # 裏のシェルがあっても idle と working は逆に数える
                scb.Row(14, "s-work", "interactive", "busy", "", 1.0, "/x", "n"),     # 裏のシェル・transcript も working → 逆ではない
                scb.Row(15, "s-grand", "interactive", "busy", "", 1.0, "/x", "n"),    # 孫のシェル（直の子でない）→ 逆に数える
                scb.Row(16, "s-node", "interactive", "busy", "", 1.0, "/x", "n")]     # 印のある非シェル → 逆に数える
        tree = sp.parse_ps(self.ps_text([
            (11, 1, "ttys001", "claude"), (21, 11, "??", self.BG_SHELL),
            (12, 1, "ttys002", "claude"), (22, 12, "??", "bash /h/.claude/hooks/office-inbox-wait.sh"),
            (13, 1, "ttys003", "claude"), (23, 13, "??", self.BG_SHELL),
            (14, 1, "ttys004", "claude"), (24, 14, "??", self.BG_SHELL),
            (15, 1, "ttys005", "claude"), (25, 15, "??", "node /x/mcp.js"), (35, 25, "??", self.BG_SHELL),
            (16, 1, "ttys006", "claude"), (26, 16, "??", "node /h/.claude/shell-snapshots/x.js")]))
        background = ig.background_shells(tree, {r.pid for r in rows})
        self.assertEqual(background, frozenset([11, 13, 14]))
        states = {"s-bg": "waiting", "s-hook": "resting", "s-idle": "working", "s-work": "working", "s-grand": "waiting",
                  "s-node": "waiting"}
        self.assertEqual(ig.mismatches(rows, states, background=background),
                         (5, [("row-2", "busy", "resting"), ("row-3", "idle", "working"), ("row-5", "busy", "waiting"),
                              ("row-6", "busy", "waiting")], 1))
        self.assertEqual(ig.mismatches(rows, states)[2], 0)                       # 木が無ければ外さない（多めに出す側）
        self.assertEqual(ig.background_shells(None, {11}), frozenset())
        self.assertEqual(ig.background_shells(tree, {True, "11", -1}), frozenset())

    def test_list_positions_count_the_rows_parse_live_dropped(self):
        """差し戻し 2 の 10: parse_live の行ごとの一覧の中の元の位置（台帳の行・形の破れで落ちた行・知らない種類も数える）。
        落ちた要素が残った行と同じ pid と sid を持っていても当てない（種類と、parse_live と同じ pid・sid の読み方で比べる）。"""
        data = [{"kind": "background", "sessionId": "x", "state": "blocked"},                        # 1 止まった台帳の行（落ちる）
                "junk",                                                                              # 2 オブジェクトでない要素
                {"kind": "remote", "pid": 1, "sessionId": "s-a"},                                    # 3 知らない種類（同じ pid と sid）
                {"kind": "interactive", "pid": True, "sessionId": "s-a", "startedAt": 1, "status": "busy"},  # 4 真偽の pid（True == 1）
                {"kind": "interactive", "pid": 1, "sessionId": "s-a", "startedAt": 1, "status": "busy"},     # 5
                {"kind": "interactive", "pid": 13, "sessionId": "s-c", "startedAt": 1, "status": "idle"},    # 6
                {"kind": "interactive", "pid": 13, "sessionId": "s-c", "startedAt": 1, "status": "idle"}]    # 7 同じ行の 2 本目
        rows = scb.parse_live(data).rows
        self.assertEqual([(r.sid, r.pid) for r in rows], [("s-a", 1), ("s-c", 13), ("s-c", 13)])
        self.assertEqual(ig.list_positions(rows, data), [5, 6, 7])           # 同じ行の 2 本目は次の要素
        self.assertEqual(ig.list_positions(rows, None), [None, None, None])
        self.assertEqual(ig.mismatches(rows, {"s-a": "waiting"}, ig.list_positions(rows, data))[1], [("row-5", "busy", "waiting")])

    ODD = "odd-short-id"                                    # 形の破れた（uuid でない）会話の id

    def home(self, tmp, with_seventh=False, ask_for=None, odd=False):
        home = Path(tmp)
        proj = home / ".claude" / "projects" / "-Users-someone-project-secret-app"
        proj.mkdir(parents=True)
        plan = [("working_tool", 10, "busy"), ("working_tool", 10, "idle"), ("waiting_said", 600, "busy"),
                ("waiting_said", 600, "waiting"), ("working_tool", 10, "shell"), (None, 0, "busy"),
                ("working_tool", 10, "waiting")]
        sids = self.SIDS[:7 if with_seventh else 6] + ([self.ODD] if odd else [])
        plan = plan[:7 if with_seventh else 6] + ([("working_tool", 10, "waiting")] if odd else [])
        # 一覧の先頭に止まった台帳の行（pid が無い＝parse_live は落とす）＝row-<番号> は一覧の中の元の位置（差し戻し 2 の 10）
        rows = [{"id": "0000000c", "cwd": "/Users/someone/project/secret-app", "kind": "background",
                 "startedAt": int(NOW * 1000) - 90000, "sessionId": "0000000c-0000-4000-8000-00000000000c",
                 "name": SECRET[3], "state": "blocked"}]
        for i, (sid, (fixture, age, status)) in enumerate(zip(sids, plan)):
            if fixture:
                path = proj / (sid + ".jsonl")
                shutil.copy(FX / (fixture + ".jsonl"), path)
                os.utime(path, (NOW - age, NOW - age))
            rows.append({"pid": 100 + i, "cwd": "/Users/someone/project/secret-app", "kind": "interactive",
                         "startedAt": int(NOW * 1000) - 60000, "sessionId": sid, "name": SECRET[3], "status": status})
        if ask_for is not None:
            # 有効な許可の掲示（心拍は --now の 1 秒前・掲示から 30 秒＝猶予の後）。parse_session はこれで state を waiting にする
            sid, aid = self.SIDS[ask_for], "ab" * 16
            posting = home / ".claude" / "office_approvals" / ("%s.%s.json" % (sid, aid))
            posting.parent.mkdir(parents=True)
            posting.write_text(json.dumps({"session": sid, "askId": aid, "tool": "Bash", "kind": "permission",
                                           "title": "x", "options": [], "ts": NOW - 30, "deadline": NOW + 600}),
                               encoding="utf-8")
            os.utime(posting, (NOW - 1, NOW - 1))
        agents = home / "agents.json"
        agents.write_text(json.dumps(rows), encoding="utf-8")
        return home, agents

    def run_tool(self, home, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OFFICE_", "RELAY_"))}
        env.update(OFFICE_HOME=str(home), HOME=str(home), OFFICE_SOURCES_CODEX="0", OFFICE_LANG="ja")
        return subprocess.run([sys.executable, str(TOOL), "--now", str(NOW), "--mismatch", *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_tool_lists_only_opposite_rows_with_short_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, agents = self.home(tmp)
            two = self.run_tool(home, "--agents", str(agents), "--json")
            self.assertEqual(two.returncode, 0, two.stderr)
            doc = json.loads(two.stdout)
            self.assertEqual(doc["checked"], 4)
            self.assertEqual([(r["label"], r["agents"], r["transcript"]) for r in doc["rows"]],
                             [(self.SIDS[1][:8], "idle", "working"), (self.SIDS[2][:8], "busy", "waiting")])
            human = self.run_tool(home, "--agents", str(agents))
            self.assertEqual(human.returncode, 0)
            self.assertIn("  1  %s  agents idle  transcript working" % self.SIDS[1][:8], human.stdout)
            for text in (two.stdout, human.stdout, two.stderr):
                for bit in SECRET + self.SIDS:
                    self.assertNotIn(bit, text)                          # 名前・パス・会話の id 全体は出さない
        with tempfile.TemporaryDirectory() as tmp:
            home, agents = self.home(tmp, with_seventh=True, odd=True)
            four = self.run_tool(home, "--agents", str(agents), "--json")
            self.assertEqual(four.returncode, 1, four.stderr)           # 3 本以上＝門 G2 の f は通らない
            rows = json.loads(four.stdout)["rows"]
            # 形の破れた id の行は一覧の 9 番目（先頭の台帳の行を数える＝parse_live の行の中の番号 8 ではない）
            self.assertEqual([r["label"] for r in rows], [s[:8] for s in self.SIDS[1:3]] + [self.SIDS[6][:8], "row-9"])
            self.assertNotIn(self.ODD, four.stdout)                      # 形の破れた短い id も丸ごと出さない（差し戻し 1 の 2）
            self.assertEqual(self.run_tool(home, "--agents", str(home / "missing.json")).returncode, 2)
            shutil.rmtree(home / ".claude" / "projects")
            self.assertEqual(self.run_tool(home, "--agents", str(agents)).returncode, 2)   # 照らせる行が 0

    def test_tool_sets_aside_background_shell_rows(self):
        """--ps の木で、busy なのに transcript が止まっている行（SIDS[2]・pid 102）に裏のシェルがあれば数えない（aside）。引数の中身は出さない。"""
        with tempfile.TemporaryDirectory() as tmp:
            home, agents = self.home(tmp)
            ps = home / "ps.txt"
            ps.write_text(self.ps_text([(102, 1, "ttys001", "claude"), (202, 102, "??", self.BG_SHELL)]), encoding="utf-8")
            got = self.run_tool(home, "--agents", str(agents), "--ps", str(ps), "--json")
            self.assertEqual(got.returncode, 0, got.stderr)
            doc = json.loads(got.stdout)
            self.assertEqual((doc["checked"], doc["aside"], doc["ps"]), (3, 1, True))
            self.assertEqual([(r["label"], r["agents"], r["transcript"]) for r in doc["rows"]],
                             [(self.SIDS[1][:8], "idle", "working")])
            human = self.run_tool(home, "--agents", str(agents), "--ps", str(ps))
            self.assertEqual(human.returncode, 0, human.stderr)
            self.assertIn("busy の 1 行は数えない", human.stdout)
            for text in (got.stdout, human.stdout, got.stderr):
                for bit in SECRET + self.SIDS + ["sleep 600", "shell-snapshots", "202"]:
                    self.assertNotIn(bit, text)
            plain = json.loads(self.run_tool(home, "--agents", str(agents), "--json").stdout)
            self.assertEqual((plain["checked"], plain["aside"], plain["ps"]), (4, 0, False))   # 木が無ければ外さない

    def test_an_ask_posting_does_not_change_the_comparison(self):
        """差し戻し 1 の 3: transcript 側は transcript だけから推定した state（掲示の上書きの前）。掲示のある会話（agents は idle・
        transcript は working）も、掲示が無いときと同じく逆の行に残る（掲示の間だけ食い違いが消えて 3 本の門が変わらない）。"""
        with tempfile.TemporaryDirectory() as tmp:
            home, agents = self.home(tmp, ask_for=1)
            got = self.run_tool(home, "--agents", str(agents), "--json")
            self.assertEqual(got.returncode, 0, got.stderr)
            doc = json.loads(got.stdout)
            self.assertEqual(doc["checked"], 4)
            self.assertEqual([(r["label"], r["agents"], r["transcript"]) for r in doc["rows"]],
                             [(self.SIDS[1][:8], "idle", "working"), (self.SIDS[2][:8], "busy", "waiting")])


if __name__ == "__main__":
    unittest.main()
