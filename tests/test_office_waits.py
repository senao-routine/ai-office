# -*- coding: utf-8 -*-
"""R147 V2-a: 待ちの札の口と、会話の待ちの理由（server/office_waits.py・契約= docs/waits.md）の番人。

守るもの:
  1. 札は検めてから使う（形・毒の値・大きさ・リンク・心拍）＝外の道具が置く物を、そのまま行へ運ばない
  2. 札から会話を引くのは pid の先祖だけ（居ない pid・pid の使い回し・起動の時刻が読めない・会話に届かない札は捨てる）。
     会話の pid は `claude agents --json` で確かめた物だけ（表示の行の pid は使わない）
  3. 札が 1 枚も無い・確かめた pid が無い時は ps を読まない。札は在るのに一覧が読めない回は「分からない」（None）＝誰にも付けない
  4. 理由の優先（確認待ちには付けない → 順番待ち → 枠の回復待ち → 指示待ち）と、付けない相手（別の機・Bot）。
     順番待ちと枠の回復待ちは state を問わない・指示待ちは waiting の時だけ
  5. 中継へ出す形（種類と順番だけ・列の名前は出さない）
  6. 走査の行と roster に載る（組の状態が代表と違う時は載せない）・前の走査の値を残さない
  7. 置き場はフォルダの fd を基準に読む・消す（リンクの置き場は読まない・消さない）
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import office_waits as ow          # noqa: E402
import source_procs                # noqa: E402

_home = Path(tempfile.mkdtemp(prefix="office_waits_home_"))
os.environ["OFFICE_HOME"] = str(_home)
_spec = importlib.util.spec_from_file_location("office_server_waits", ROOT / "server" / "office_server.py")
office = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(office)

NOW = 1_800_000_000.0
LSTART_OLD = "Mon Jan  1 00:00:00 2024"       # どの札の since よりも前に起きたプロセス


def proc(pid, ppid, lstart=LSTART_OLD, name="zsh"):
    return source_procs.Proc(pid, ppid, "ttys001", lstart, name, name)


def tree_of(*procs):
    return {p.pid: p for p in procs}


class _Home(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="office_waits_"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.dir = self.home / ".claude" / "office_waits"

    def put(self, name, data, age=0.0, raw=None):
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        path.write_bytes(raw if raw is not None else json.dumps(data).encode("utf-8"))
        os.utime(path, (NOW - age, NOW - age))
        return path

    def ticket(self, **over):
        base = {"v": 1, "pid": 500, "lane": "verify-heavy", "since": NOW - 30, "ahead": 1}
        base.update(over)
        return base


class TicketTest(_Home):
    def test_a_good_ticket_is_read(self):
        self.put("verify-heavy-500.json", self.ticket())
        self.assertEqual(ow.read_tickets(self.home, NOW), [{"pid": 500, "lane": "verify-heavy", "since": NOW - 30, "ahead": 1}])

    def test_poison_values_are_dropped(self):
        bad = [
            {"v": 2}, {"v": True}, {"pid": True}, {"pid": 1}, {"pid": -5}, {"pid": "500"}, {"pid": 2 ** 40},
            {"lane": "Verify"}, {"lane": ""}, {"lane": "a" * 25}, {"lane": "-x"}, {"lane": "a b"}, {"lane": "検査"}, {"lane": 5},
            {"lane": "x\n"},
            {"since": NOW + 301}, {"since": NOW - 8 * 86400}, {"since": float("nan")}, {"since": float("inf")}, {"since": "now"},
            {"since": True},
            {"ahead": -1}, {"ahead": 999}, {"ahead": True}, {"ahead": 1.5}, {"ahead": None},
        ]
        for i, over in enumerate(bad):
            self.put(f"t{i}.json", self.ticket(**over))
        self.put("list.json", None, raw=b"[1,2]")
        self.put("broken.json", None, raw=b"{not json")
        self.put("binary.json", None, raw=b"\xff\xfe{}")
        self.put("big.json", None, raw=json.dumps(self.ticket()).encode() + b" " * 1100)   # 頭は正しい札でも、大きすぎれば読まない
        self.assertEqual(ow.read_tickets(self.home, NOW), [])
        self.put("huge.json", None, raw=b'{"v":1,"pid":500,"lane":"git","since":1' + b"0" * 400 + b',"ahead":0}')   # float にできない整数
        self.assertEqual(ow.read_tickets(self.home, NOW), [])
        self.put("ok.json", self.ticket(ahead=998, since=NOW + 299))          # 端の値は通る・毒の札が混じっていても読める
        self.assertEqual(len(ow.read_tickets(self.home, NOW)), 1)

    def test_names_links_and_other_files_are_ignored(self):
        good = self.put("good.json", self.ticket())
        for name in (".hidden.json", "a.txt", "sp ace.json", "x" * 65 + ".json", "..json", "a.json.tmp"):
            self.put(name, self.ticket(pid=600))
        (self.dir / "sub.json").mkdir()
        os.symlink(good, self.dir / "link.json")
        os.link(good, self.dir / "hard.json")                                  # ハードリンクが在る札（2 本とも）は読まない
        self.assertEqual(ow.read_tickets(self.home, NOW), [])
        (self.dir / "hard.json").unlink()
        self.assertEqual([t["pid"] for t in ow.read_tickets(self.home, NOW)], [500])

    def test_heartbeat_decides_life(self):
        self.put("fresh.json", self.ticket(pid=501), age=44)
        self.put("stale.json", self.ticket(pid=502), age=46)
        self.put("future.json", self.ticket(pid=503), age=-301)
        self.assertEqual([t["pid"] for t in ow.read_tickets(self.home, NOW)], [501])

    def test_missing_or_odd_directory_is_empty(self):
        self.assertEqual(ow.read_tickets(self.home, NOW), [])
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "office_waits").write_text("not a dir")
        self.assertEqual(ow.read_tickets(self.home, NOW), [])

    def test_a_linked_directory_is_neither_read_nor_pruned(self):
        """置き場がリンクなら読まない・消さない（リンク先の同じ名前のファイルに触らない）。"""
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        victim = elsewhere / "old.json"
        victim.write_text(json.dumps(self.ticket()))
        os.utime(victim, (NOW - 5, NOW - 5))
        (self.home / ".claude").mkdir()
        os.symlink(elsewhere, self.home / ".claude" / "office_waits")
        self.assertEqual(ow.read_tickets(self.home, NOW), [])
        os.utime(victim, (NOW - 9999, NOW - 9999))
        self.assertEqual(ow.prune(self.home, NOW), 0)
        self.assertTrue(victim.exists())

    def test_at_most_64_tickets_are_read(self):
        for i in range(70):
            self.put(f"t{i:03d}.json", self.ticket(pid=1000 + i))
        self.assertEqual(len(ow.read_tickets(self.home, NOW)), 64)

    def test_prune_removes_only_dead_tickets(self):
        self.put("dead.json", self.ticket(), age=601)
        self.put("alive.json", self.ticket(), age=10)
        self.put("resting.json", self.ticket(), age=599)
        keep = self.put("notes.txt", self.ticket(), age=9999)
        self.assertEqual(ow.prune(self.home, NOW), 1)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["alive.json", "notes.txt", "resting.json"])
        self.assertTrue(keep.exists())
        self.assertEqual(ow.prune(self.home / "nowhere", NOW), 0)


class TurnTest(_Home):
    PIDS = {100: "sess-a", 200: "sess-b"}       # 一覧（claude agents --json）で確かめた会話の pid

    def waits(self, tree, pids=None):
        return ow.turn_waits(self.home, NOW, self.PIDS if pids is None else pids, read_tree=lambda: tree)

    def test_ticket_reaches_its_session_through_ancestors(self):
        self.put("a.json", self.ticket(pid=500, ahead=1))
        tree = tree_of(proc(100, 1, name="claude"), proc(400, 100), proc(450, 400), proc(500, 450, name="python3"))
        self.assertEqual(self.waits(tree), {"sess-a": {"k": "turn", "n": 2, "lane": "verify-heavy"}})

    def test_no_tickets_means_no_process_listing(self):
        calls = []

        def listing():                      # 例外にすると turn_waits の中で握られる＝呼ばれた数で見る
            calls.append(1)
            return {}
        self.assertEqual(ow.turn_waits(self.home, NOW, self.PIDS, read_tree=listing), {})
        self.assertEqual(calls, [], "札が無いのに ps を読んだ")
        self.put("a.json", self.ticket())
        for none in ({}, None, {True: "y"}, {1: "init"}, {300: ""}, {"300": "s"}):
            self.assertEqual(ow.turn_waits(self.home, NOW, none, read_tree=listing), {}, none)
        self.assertEqual(calls, [], "確かめた pid が無いのに ps を読んだ")
        self.assertIsNone(ow.turn_waits(self.home, NOW, self.PIDS, read_tree=listing))   # 空の一覧＝読めなかった回
        self.assertEqual(calls, [1])        # 札と pid が在れば 1 回だけ読む

    def test_dead_reused_and_unowned_tickets_are_dropped(self):
        self.put("gone.json", self.ticket(pid=900))                                 # 居ない pid
        self.put("reused.json", self.ticket(pid=500, since=NOW - 3600))             # since がプロセスの起動より前
        self.put("orphan.json", self.ticket(pid=700))                               # 先祖に会話が居ない
        started = time.strftime("%a %b %e %H:%M:%S %Y", time.gmtime(NOW - 60))
        tree = tree_of(proc(100, 1, name="claude"), proc(500, 100, lstart=started), proc(700, 1))
        self.assertEqual(self.waits(tree), {})
        self.put("reused.json", self.ticket(pid=500, since=NOW - 61))               # 起動の 1 秒前までは余裕の内
        self.assertEqual(list(self.waits(tree)), ["sess-a"])
        unknown = tree_of(proc(100, 1, name="claude"), proc(500, 100, lstart="いつか"))  # 起動の時刻が読めない＝同じプロセスと言えない
        self.assertEqual(self.waits(unknown), {})

    def test_the_earliest_ticket_wins_per_session_and_n_is_capped(self):
        self.put("late.json", self.ticket(pid=500, since=NOW - 10, ahead=0, lane="git"))
        self.put("early.json", self.ticket(pid=501, since=NOW - 90, ahead=400, lane="render"))
        self.put("other.json", self.ticket(pid=600, since=NOW - 5, ahead=0, lane="codex"))
        tree = tree_of(proc(100, 1), proc(500, 100), proc(501, 100), proc(200, 1), proc(600, 200))
        self.assertEqual(self.waits(tree), {"sess-a": {"k": "turn", "n": 99, "lane": "render"},
                                            "sess-b": {"k": "turn", "n": 1, "lane": "codex"}})

    def test_depth_and_cycles_do_not_hang(self):
        self.put("deep.json", self.ticket(pid=1020))
        chain = [proc(100, 1)] + [proc(1000 + i, 999 + i if i else 100) for i in range(21)]     # 会話まで 21 段
        self.assertEqual(self.waits(tree_of(*chain)), {})
        self.put("deep.json", self.ticket(pid=1015))                                            # 16 段は届く
        self.assertEqual(list(self.waits(tree_of(*chain))), ["sess-a"])
        self.put("loop.json", self.ticket(pid=800))
        self.assertEqual(list(self.waits(tree_of(*chain, proc(800, 801), proc(801, 800)))), ["sess-a"])

    def test_a_failed_listing_is_unknown_not_empty(self):
        """札は在るのにプロセスの一覧が読めない回は「分からない」（None）。「順番待ちは居ない」（{}）と区別する。"""
        self.put("a.json", self.ticket())
        self.assertIsNone(self.waits(None))
        self.assertIsNone(self.waits({}))
        self.assertIsNone(ow.turn_waits(self.home, NOW, self.PIDS, read_tree=lambda: 1 / 0))


class ReasonTest(unittest.TestCase):
    TURN = {"k": "turn", "n": 2, "lane": "git"}

    def test_priority(self):
        limit = {"err": {"k": "limit", "ago": 5}, "state": "waiting"}
        self.assertEqual(ow.reason({"state": "working"}, self.TURN), self.TURN)
        self.assertEqual(ow.reason(limit, self.TURN), self.TURN)
        self.assertEqual(ow.reason(limit), {"k": "quota"})
        self.assertEqual(ow.reason({"state": "waiting"}), {"k": "idle"})
        self.assertIsNone(ow.reason({"state": "working"}))
        self.assertEqual(ow.reason({"state": "waiting", "err": {"k": "api", "ago": 1}}), {"k": "idle"})

    def test_turn_and_quota_do_not_depend_on_state_but_idle_does(self):
        """長く並んだ会話・上限で止まって 30 分たった会話は state が resting になる＝それでも理由は変わらない。休憩だけの会話には付けない。"""
        self.assertEqual(ow.reason({"state": "resting"}, self.TURN), self.TURN)
        self.assertEqual(ow.reason({"state": "resting", "err": {"k": "limit", "ago": 4000}}), {"k": "quota"})
        self.assertEqual(ow.reason({"state": "working", "err": {"k": "limit", "ago": 1}}), {"k": "quota"})
        self.assertIsNone(ow.reason({"state": "resting"}))
        self.assertIsNone(ow.reason({"state": "resting", "err": {"k": "api", "ago": 9}}))

    def test_someone_being_asked_never_waits(self):
        for row in ({"state": "waiting", "ask": {"tool": "Bash"}}, {"state": "waiting", "approvalMin": 3},
                    {"state": "waiting", "question": "どちらにしますか"}):
            self.assertIsNone(ow.reason(row, self.TURN), row)

    def test_other_machines_and_bots_do_not_wait(self):
        self.assertIsNone(ow.reason({"state": "waiting", "external": {"site": "mini"}}, self.TURN))
        self.assertIsNone(ow.reason({"state": "waiting", "vendor": "bot"}, self.TURN))
        self.assertEqual(ow.reason({"state": "waiting", "vendor": "codex"}), {"k": "idle"})
        self.assertIsNone(ow.reason(None))

    def test_the_returned_turn_is_a_copy(self):
        got = ow.reason({"state": "working"}, self.TURN)
        got["n"] = 50
        self.assertEqual(self.TURN["n"], 2)


class CleanTest(unittest.TestCase):
    def test_only_the_fixed_shape_goes_out(self):
        self.assertEqual(ow.clean({"k": "turn", "n": 3, "lane": "verify-heavy", "x": 1}), {"k": "turn", "n": 3})
        self.assertEqual(ow.clean({"k": "quota", "at": 1_800_003_600, "n": 2}), {"k": "quota"})
        self.assertEqual(ow.clean({"k": "idle", "n": 2, "at": 5}), {"k": "idle"})
        self.assertEqual(ow.clean({"k": "turn", "n": 0}), {"k": "turn"})
        self.assertEqual(ow.clean({"k": "turn", "n": 100}), {"k": "turn"})
        self.assertEqual(ow.clean({"k": "turn", "n": True}), {"k": "turn"})
        for bad in (None, "idle", [], {"k": "time"}, {"k": "<img>"}, {"n": 1}, {"k": ["turn"]}, {"k": ("turn",)}):
            self.assertIsNone(ow.clean(bad), bad)


class ScanWiringTest(_Home):
    """走査の行と roster に載る所（office_server._apply_waits・group_by_project）。"""

    def setUp(self):
        super().setUp()
        self._home, self._tw = office._HOME, office.office_waits.turn_waits
        office._HOME = self.home

        def restore():
            office._HOME, office.office_waits.turn_waits = self._home, self._tw
        self.addCleanup(restore)

    def rows(self):
        return [
            {"session": "s-turn", "state": "working", "pid": 100, "wait": {"k": "idle"}},      # 前の走査の値は残さない
            {"session": "s-limit", "state": "waiting", "err": {"k": "limit", "ago": 9}},
            {"session": "s-idle", "state": "waiting"},
            {"session": "s-ask", "state": "waiting", "ask": {"tool": "Bash", "kind": "permission"}},
            {"session": "s-work", "state": "working", "wait": {"k": "idle"}},
            {"session": "bot-x", "state": "waiting", "vendor": "bot"},
        ]

    def test_rows_get_their_reason_and_stale_ones_are_removed(self):
        office.office_waits.turn_waits = lambda home, now, pids: {"s-turn": {"k": "turn", "n": 1, "lane": "git"}}
        rows = self.rows()
        office._apply_waits(rows, NOW, {})
        got = {r["session"]: r.get("wait") for r in rows}
        self.assertEqual(got, {"s-turn": {"k": "turn", "n": 1, "lane": "git"}, "s-limit": {"k": "quota"},
                               "s-idle": {"k": "idle"}, "s-ask": None, "s-work": None, "bot-x": None})

    def test_only_pids_confirmed_by_the_agents_listing_are_used(self):
        """札から会話を引く pid は agents の索引の物だけ（行の pid＝裏のジョブの控えから補った古い値かもしれない＝は渡さない）。"""
        seen = []
        office.office_waits.turn_waits = lambda home, now, pids: seen.append(dict(pids)) or {}
        agents = {"s-turn": {"kind": "interactive", "pid": 777}, "s-idle": {"kind": "interactive", "pid": None},
                  "s-limit": "broken", "gone-session": {"kind": "interactive", "pid": 888}}
        office._apply_waits(self.rows(), NOW, agents)
        self.assertEqual(seen, [{777: "s-turn"}])
        office._apply_waits(self.rows(), NOW, None)
        self.assertEqual(seen[-1], {})

    def test_an_unknown_round_and_a_failure_leave_no_reason_at_all(self):
        for broken in (lambda home, now, pids: None, lambda home, now, pids: 1 / 0):
            office.office_waits.turn_waits = broken
            rows = self.rows()
            office._apply_waits(rows, NOW, {})
            self.assertEqual([r.get("wait") for r in rows], [None] * 6)

    def test_real_ticket_without_a_confirmed_session_reads_no_tree(self):
        self.put("a.json", self.ticket())
        self.assertEqual(len(ow.read_tickets(self.home, NOW)), 1)                  # 札は生きている（走査と同じ時刻で見る）
        seen = []
        real = source_procs.read_tree
        source_procs.read_tree = lambda *a, **k: seen.append(1) or {}
        self.addCleanup(setattr, source_procs, "read_tree", real)
        rows = [{"session": "s-idle", "state": "waiting", "pid": 500}]
        office._apply_waits(rows, NOW, {})
        self.assertEqual((rows[0]["wait"], seen), ({"k": "idle"}, []))
        office._apply_waits(rows, NOW, {"s-idle": {"kind": "interactive", "pid": 500}})   # 確かめた pid が在れば読む＝空の一覧は「分からない」
        self.assertEqual((rows[0].get("wait"), seen), (None, [1]))

    def test_roster_carries_the_lead_reason_only_when_the_group_agrees(self):
        base = {"cwd": "/w/p", "dept": "p", "age": 5, "kind": "idle", "verb": "", "target": ""}
        solo = [dict(base, session="s1", state="waiting", wait={"k": "idle"})]
        roster = office.group_by_project(solo, "ja", mode="session")
        self.assertEqual(roster[0]["wait"], {"k": "idle"})
        pair = [dict(base, session="s1", state="waiting", age=3, wait={"k": "idle"}),
                dict(base, session="s2", state="working", age=9)]
        roster = office.group_by_project(pair, "ja", mode="project")
        self.assertEqual((roster[0]["state"], "wait" in roster[0]), ("working", False))
        turn = [dict(base, session="s1", state="working", wait={"k": "turn", "n": 2, "lane": "git"})]
        roster = office.group_by_project(turn, "ja", mode="session")
        self.assertEqual(roster[0]["wait"], {"k": "turn", "n": 2, "lane": "git"})
        roster[0]["wait"]["n"] = 9
        self.assertEqual(turn[0]["wait"]["n"], 2)                                  # 行の値を共有しない


if __name__ == "__main__":
    unittest.main()
