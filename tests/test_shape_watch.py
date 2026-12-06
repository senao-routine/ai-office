# -*- coding: utf-8 -*-
"""たまにしか居ない形の見張り tools/shape_watch.py の番人（R144-M3・正本= docs/session-identity.md の 6〜7 節）。
実物の CLI は起こさない（読み手・子の起こし方・時計を差し替える・採取は合成の世界を probe_cli の入口に通す）。

  ① 形の読み方: 部屋の子＝claude_rest に --print と --sdk-url・返事を待っている行＝interactive で status が waiting か waitingFor
     （tests/_live_recorded の読み方と同じ）
  ② 見張り: 同じ物が 2 回続けて見えたら採る・ほかの形は主の形が続いて見えてから grace まで待つ（来なければ居る形だけで）・
     ほかの形は主の形が居る回だけ見る・期限の最後の回は grace を待たない・--once は 1 回の確かめ・読めない回は居ないに数える・
     出すのは数だけ
  ③ 採る: probe の終了コードが 0 でない回はその採取を消して 1（匿名化へ進まない）・匿名化が断った回は生の採取を残して 1・
     通れば候補（6＋1 ファイル）が残って生の採取は消える・候補に欲しい形が残らない／木と一覧が合わない回は 1・--keep-raw は切り出しへ渡す
  ④ 終了コード（0／1／2／3）と使い方の誤り（子を起こさない）・候補の置き場と一時フォルダはリポジトリの外・--until は次に来るその時刻
  ⑤ --apply: 揃っていれば対で写す・揃っていない／知らない物／リンク／読めない JSON／置けない値／写し先そのもの は何も写さない（2）・
     写す途中の失敗でも片方だけにならない（1）
"""
import contextlib
import copy
import datetime
import io
import json
import math
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))
import shape_watch as sw  # noqa: E402
import capture_fixture as cf  # noqa: E402
import probe_cli  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402
import _live_recorded as recorded  # noqa: E402

NOW = 1763600000.0
HOME = "/Users/zzwatchuser"
SECRETS = ("zzwatchuser", "zzwatchhost", "zz-watch")


def sid(n):
    return "dddddddd-4444-4444-8444-%012d" % n


def world(room=True, extra_claude=False):
    """collect() が返す形の合成の世界（summarize が rc 0・U9 の 6 通り）。返事を待っている行が 1 本・部屋の本体の下に部屋の子が 1 本
    （room=False で居ない）。extra_claude＝一覧に載らない会話が木に 1 本（差 −1＝probe は通すが契約の「差 0」は赤になる形）。"""
    home, ms = HOME, int(NOW * 1000)
    lstart = "Wed Nov 19 01:00:00 2025"
    agents = [{"id": sid(3)[:8], "cwd": home + "/zz-watch-proj", "kind": "background", "startedAt": ms - 9000000,
               "sessionId": sid(3), "name": "zz-watch-old", "state": "blocked"},
              {"pid": 6001, "cwd": home + "/zz-watch-proj", "kind": "interactive", "startedAt": ms - 60000,
               "sessionId": sid(1), "name": "zz-watch-one", "status": "idle"},
              {"pid": 6101, "cwd": home + "/zz-watch-proj", "kind": "interactive", "startedAt": ms - 50000,
               "sessionId": sid(2), "name": "zz-watch-two", "status": "waiting", "waitingFor": "permission prompt"}]
    ps = ["    1     0 ??       %s     /sbin/launchd" % lstart,
          " 4000     1 ??       %s     /opt/homebrew/bin/tmux -L zz-watch-tmux" % lstart,
          " 6000  4000 ttys001  %s     /bin/zsh -l" % lstart,
          " 6001  6000 ttys001  %s     %s/.local/bin/claude --model zz-watch-model" % (lstart, home),
          " 6100  4000 ttys002  %s     /bin/zsh -l" % lstart,
          " 6101  6100 ttys002  %s     %s/.local/bin/claude -n zz-watch-two" % (lstart, home)]
    sessions = [(6001, sid(1)), (6101, sid(2))]
    if room:
        agents.append({"pid": 6201, "cwd": home + "/zz-watch-proj", "kind": "interactive", "startedAt": ms - 40000,
                       "sessionId": sid(4), "name": "zz-watch-room", "status": "busy"})
        ps += [" 6200  4000 ttys003  %s     %s/.local/bin/claude remote-control --spawn --name zz-watch-room" % (lstart, home),
               " 6201  6200 ttys003  %s     %s/.local/bin/claude.exe --print --sdk-url https://zz-watch-room/x --resume zzr"
               % (lstart, home)]
        sessions.append((6201, sid(4)))
    if extra_claude:
        ps.append(" 6300  4000 ttys004  %s     %s/.local/bin/claude --model zz-watch-model" % (lstart, home))
    comm = "\n".join([" 4000 /opt/homebrew/bi /opt/homebrew/bin/tmux -L zz-watch-tmux",
                      " 6001 %-16s %s/.local/bin/claude --model zz-watch-model" % ((home + "/.local")[:16], home)]) + "\n"
    registry = {pid: json.dumps({"pid": pid, "sessionId": s, "cwd": home + "/zz-watch-proj", "procStart": lstart,
                                 "kind": "interactive", "entrypoint": "cli", "version": "9.9.9"}).encode("utf-8")
                for pid, s in sessions}
    tmpd = "/var/folders/zz/zzwatchuser/T/aioffice-u9-w"
    real = "/private" + tmpd
    marks = {r: "%s/%s.lock" % (tmpd, c) for r, c in (("held", "a"), ("held2", "b"), ("idle", "c"), ("missing", "d"))}
    held = "p7100\0cPython\0\nf3\0n%s/a.lock\0\n" % real
    both = "p7100\0cPython\0\nf3\0n%s/a.lock\0\nf4\0n%s/b.lock\0\n" % (real, real)
    gone = "lsof: status error on %s/d.lock: No such file or directory\n" % real
    cases = [dict(case=case, roles=roles, rc=rc, why="", stdout=out, stderr=err) for case, roles, rc, out, err in (
        ("idle", ["idle"], 1, "", ""), ("missing", ["missing"], 1, "", gone), ("held", ["held"], 0, held, ""),
        ("held+idle", ["held", "idle"], 1, held, ""), ("held+held2", ["held", "held2"], 0, both, ""),
        ("held+missing", ["held", "missing"], 1, held, gone))]
    res = probe_cli.Res
    return {"home": home, "user": "zzwatchuser", "host": "zzwatchhost.local", "capturedAt": NOW,
            "attested": datetime.date.fromtimestamp(NOW).isoformat(), "claude_found": True, "claude_version": "9.9.9",
            "help": {"efforts": ["low", "high"], "permission_modes": ["default", "plan"],
                     "flags": ["--model", "--resume", "-n", "--print", "--name"]},
            "agents": res(0, json.dumps(agents).encode("utf-8"), b"", "", 0.1), "agents_sec": 0.1,
            "ps": res(0, ("\n".join(ps) + "\n").encode("utf-8"), b"", "", 0.1),
            "comm": res(0, comm.encode("utf-8"), b"", "", 0.1),
            "registry": registry, "consistent": True, "attempts": 1, "lstart_localized": True,
            "u9": {"dir": tmpd, "real": real, "holder": 7100, "marks": marks, "cases": cases}, "lsof_version": "4.91",
            "codex": {"found": True, "version": "9.9.8",
                      "models": [{"slug": "zz-watch-model-a", "efforts": ["low", "ultra"]},
                                 {"slug": "zz-watch-model-b", "efforts": ["low"]}]},
            "codex_locks": {"locks": 0, "holders": 0}, "config": {".claude/settings.json": "unchanged"}}


class Clock:
    """偽の時計と眠り方（眠ると時計が進む）。止まらない見張りは上限で AssertionError（変異で無限に回らない）。"""

    def __init__(self, start=NOW):
        self.t, self.sleeps = start, []

    def __call__(self):
        return self.t

    def sleep(self, sec):
        self.sleeps.append(sec)
        if len(self.sleeps) > 5000:
            raise AssertionError("見張りが止まらない")
        self.t += sec


class FakeReader:
    """見るたびに列の次の値を返す偽の読み手（列が尽きたら最後の値のまま・None＝読めなかった回）。呼ばれた回数を数える。"""

    def __init__(self, room=(), waiting=()):
        self.seq = {"room": list(room), "waiting": list(waiting)}
        self.calls = {"room": 0, "waiting": 0}

    def _next(self, shape):
        seq, i = self.seq[shape], self.calls[shape]
        self.calls[shape] += 1
        value = seq[min(i, len(seq) - 1)] if seq else ()
        return None if value is None else frozenset(value)

    def room(self):
        return self._next("room")

    def waiting(self):
        return self._next("waiting")


class FakeRun:
    """子の起こし方の偽物: probe_cli は collect を合成の世界に替えて入口（main）を回す・capture_fixture は本物の入口（main）。
    呼ばれた子と引数を残す。after_probe(採取先, 終了コード) で probe の後の採取と終了コードを替えられる。
    cap に世界の list を渡すと probe の回ごとに次の世界（尽きたら最後のまま）＝取り直しの回で世界を替える。"""

    def __init__(self, cap, after_probe=None):
        self.caps = list(cap) if isinstance(cap, list) else [cap]
        self.after_probe, self.calls, self.probes = after_probe, [], 0

    def __call__(self, argv, timeout):
        tool, args = Path(argv[1]).name, list(argv[2:])
        self.calls.append((tool, args))
        quiet = io.StringIO()
        if tool == "probe_cli.py":
            cap = self.caps[min(self.probes, len(self.caps) - 1)]
            self.probes += 1
            with mock.patch.object(probe_cli, "collect", return_value=copy.deepcopy(cap)), \
                    contextlib.redirect_stdout(quiet):
                rc = probe_cli.main(args)
            return self.after_probe(Path(args[1]), rc) if self.after_probe else rc
        if tool == "capture_fixture.py":
            try:
                with contextlib.redirect_stdout(quiet):
                    cf.main(args)
            except SystemExit as exc:
                return exc.code if isinstance(exc.code, int) else 1
            return 0
        raise AssertionError("知らない子: " + tool)


def forbid(argv, timeout):
    raise AssertionError("子を起こした")


def found(folder, prefix):
    return sorted(p for p in Path(folder).iterdir() if p.name.startswith(prefix))


class ShapeRulesTest(unittest.TestCase):
    def test_room_child_rule(self):
        """部屋の子＝claude（空白を含む道筋も）で --print と --sdk-url の両方。tests/_live_recorded と同じ読み方。"""
        lines = [(10, 1, "ttys001", "/x/claude --print --sdk-url u"),
                 (11, 1, "ttys001", "/x/claude.exe --print"),
                 (12, 1, "ttys001", "/x/claude --sdk-url u"),
                 (13, 1, "ttys001", "/x/node --print --sdk-url u"),
                 (14, 1, "??", "/x/App Support/claude --print --sdk-url u"),
                 (15, 1, "ttys002", "/x/claude remote-control --spawn"),
                 (16, 1, "ttys002", "/x/claude.exe --resume r --print --sdk-url u")]
        tree = sp.parse_ps("\n".join("%5d %5d %-8s Mon Jan  1 00:00:00 2001     %s" % row for row in lines))
        self.assertEqual(sw.room_children(tree), frozenset({10, 14, 16}))
        self.assertEqual({pid for pid, proc in tree.items() if recorded.is_room_child(proc)}, {10, 14, 16})

    def test_waiting_row_rule(self):
        """返事を待っている行＝interactive で status が waiting か waitingFor を持つ（裏の行は数えない）。"""
        rows = [{"kind": "interactive", "pid": 10, "sessionId": sid(1), "startedAt": 1, "status": "waiting"},
                {"kind": "interactive", "pid": 11, "sessionId": sid(2), "startedAt": 1, "status": "busy",
                 "waitingFor": "permission prompt"},
                {"kind": "interactive", "pid": 12, "sessionId": sid(5), "startedAt": 1, "status": "idle"},
                {"kind": "background", "pid": 13, "sessionId": sid(6), "status": "waiting", "waitingFor": "input needed"}]
        self.assertEqual(sw.waiting_sids(scb.parse_live(json.dumps(rows))), frozenset({sid(1), sid(2)}))
        self.assertEqual(recorded.waiting_rows(rows)[1], {sid(1), sid(2)})


class WatchTest(unittest.TestCase):
    def watch(self, reader, want=("room",), once=False, grace=600.0, span=3600.0):
        clock, lines = Clock(), []
        deadline = math.inf if once else clock.t + span
        seen = sw.watch(want, reader, 30.0, grace, deadline, once, clock, clock.sleep, lines.append)
        return seen, clock, lines

    def test_the_same_one_twice_in_a_row(self):
        for rooms, looks in (([(), (7,), (7,)], 3), ([(7,), (), (7,), (7,)], 4),
                             ([(7,), (8,), (8,)], 3), ([(7, 8), (8, 9)], 2)):
            with self.subTest(rooms=rooms):
                seen, clock, _ = self.watch(FakeReader(room=rooms))
                self.assertEqual((seen.held, seen.looks), (frozenset({"room"}), looks))
                self.assertEqual(clock.t, NOW + 30 * (looks - 1))

    def test_others_wait_up_to_the_grace(self):
        # 返事を待っている行が来ない: 部屋の子が続いて見えた回（30 秒）から 10 分で、居る形だけで採る
        seen, clock, _ = self.watch(FakeReader(room=[(7,)], waiting=[()]), want=("room", "waiting"))
        self.assertEqual((seen.held, clock.t), (frozenset({"room"}), NOW + 30 + 600))
        # 来た: 2 回続けて見えた回に両方で採る（grace の前）
        seen, clock, _ = self.watch(FakeReader(room=[(7,)], waiting=[(), (), ("s",), ("s",)]), want=("room", "waiting"))
        self.assertEqual((seen.held, clock.t), (frozenset({"room", "waiting"}), NOW + 90))

    def test_others_are_read_only_while_the_primary_is_there(self):
        reader = FakeReader(room=[(), (), (), (7,), (7,)], waiting=[("s",)])
        seen, _, _ = self.watch(reader, want=("room", "waiting"))
        self.assertEqual((seen.held, seen.looks), (frozenset({"room", "waiting"}), 5))
        self.assertEqual(reader.calls, {"room": 5, "waiting": 2})

    def test_grace_starts_again_when_the_primary_goes(self):
        reader = FakeReader(room=[(7,), (7,), (), (7,), (7,)], waiting=[()])
        seen, clock, _ = self.watch(reader, want=("room", "waiting"), grace=60.0)
        self.assertEqual((seen.held, clock.t), (frozenset({"room"}), NOW + 120 + 60))   # 続いて見えた 2 度目（120 秒）から数え直す

    def test_the_last_look_before_the_deadline_does_not_wait(self):
        seen, clock, _ = self.watch(FakeReader(room=[(7,)], waiting=[()]), want=("room", "waiting"), span=90.0)
        self.assertEqual((seen.held, clock.t), (frozenset({"room"}), NOW + 90))
        seen, clock, _ = self.watch(FakeReader(room=[()]), span=90.0)
        self.assertEqual((seen.held, seen.looks, clock.t), (frozenset(), 4, NOW + 90))

    def test_until_the_deadline_without_the_shape(self):
        seen, clock, _ = self.watch(FakeReader(room=[()]))
        self.assertEqual((seen.held, seen.looks, clock.t), (frozenset(), 121, NOW + 3600))

    def test_once_is_one_check(self):
        seen, clock, _ = self.watch(FakeReader(room=[()]), once=True)
        self.assertEqual((seen.held, seen.looks, clock.sleeps), (frozenset(), 1, []))
        seen, clock, _ = self.watch(FakeReader(room=[(7,), (7,)]), once=True)
        self.assertEqual((seen.held, seen.looks, clock.sleeps), (frozenset({"room"}), 2, [30.0]))
        seen, clock, _ = self.watch(FakeReader(room=[(7,), ()]), once=True)
        self.assertEqual((seen.held, seen.looks), (frozenset(), 2))
        # grace は待たない（返事を待っている行が居なくても部屋の子だけで採る）
        seen, clock, _ = self.watch(FakeReader(room=[(7,)], waiting=[()]), want=("room", "waiting"), once=True)
        self.assertEqual((seen.held, seen.looks), (frozenset({"room"}), 2))

    def test_waiting_alone_is_the_primary(self):
        reader = FakeReader(room=[(7,)], waiting=[("s",), ("s",)])
        seen, _, _ = self.watch(reader, want=("waiting",))
        self.assertEqual((seen.held, seen.looks, reader.calls["room"]), (frozenset({"waiting"}), 2, 0))

    def test_unreadable_looks_count_as_absent(self):
        seen, _, _ = self.watch(FakeReader(room=[(7,), None, (7,), (7,)]))
        self.assertEqual((seen.held, seen.looks, seen.fails["room"]), (frozenset({"room"}), 4, 1))

        class Flaky(FakeReader):
            def room(self):
                value = super().room()
                if self.calls["room"] == 2:
                    raise OSError("読めない")
                return value
        seen, _, _ = self.watch(Flaky(room=[(7,)]))
        self.assertEqual((seen.held, seen.looks, seen.fails["room"]), (frozenset({"room"}), 4, 1))

    def test_only_counts_are_said(self):
        reader = FakeReader(room=[(48213,), (48213,)], waiting=[("zz-watch-sid-77",), ("zz-watch-sid-77",)])
        seen, _, lines = self.watch(reader, want=("room", "waiting"))
        said = "\n".join(lines)
        self.assertIn("部屋の子 1 本・返事を待っている行 1 本", said)
        self.assertNotIn("48213", said)
        self.assertNotIn("zz-watch-sid", said)


class TakeTest(unittest.TestCase):
    """見えた → probe_cli（合成の世界）→ capture_fixture（本物の入口）→ 候補。一時フォルダは毎回新しい（リポジトリの外）。"""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="shape-watch-"))
        self.addCleanup(shutil.rmtree, self.base, True)

    def main(self, *argv, run, reader=None):
        tmp = Path(tempfile.mkdtemp(dir=self.base))
        clock, lines = Clock(), []
        reader = reader or FakeReader(room=[(7,)], waiting=[("s",)])
        rc = sw.main(list(argv), reader=reader, run=run, clock=clock, sleep=clock.sleep, tmp=tmp, log=lines.append)
        return rc, "\n".join(lines), tmp

    def test_a_good_capture_leaves_a_candidate_and_no_raw(self):
        run = FakeRun(world())
        rc, said, tmp = self.main("--once", "--want", "room,waiting", run=run)
        self.assertEqual(rc, 0, said)
        self.assertEqual([tool for tool, _ in run.calls], ["probe_cli.py", "capture_fixture.py"])
        self.assertEqual(found(tmp, probe_cli.CAPTURE_PREFIX), [])                   # 生の採取は消えた
        cands = found(tmp, sw.CANDIDATE_PREFIX)
        self.assertEqual(len(cands), 1)
        self.assertEqual({p.name for p in cands[0].iterdir()}, set(sw.CANDIDATE_FILES))
        self.assertEqual(sw.candidate_facts(cands[0]), {"room": 1, "waiting": 1, "only_rows": 0, "only_tree": 0})
        self.assertIn("✓ 候補", said)
        for raw in SECRETS:
            self.assertNotIn(raw, said)

    def test_probe_refusal_drops_its_capture(self):
        broken = dict(world(), agents=probe_cli.Res(0, b"[]", b"", "", 0.1))   # 木に会話が居るのに一覧が 0 件＝probe は 1
        for label, run in (("probe が断った", FakeRun(broken)),
                           ("時間切れ", FakeRun(world(), after_probe=lambda raw, rc: None))):
            with self.subTest(label):
                rc, said, tmp = self.main("--once", run=run)
                self.assertEqual(rc, 1, said)
                self.assertEqual([tool for tool, _ in run.calls], ["probe_cli.py"])          # 匿名化へ進まない
                self.assertEqual(found(tmp, probe_cli.CAPTURE_PREFIX), [])                   # その採取は消した
                self.assertEqual(found(tmp, sw.CANDIDATE_PREFIX), [])
                self.assertIn("生の採取を消した", said)

    def test_anonymizer_refusal_keeps_the_raw(self):
        def drop_attest(raw, rc):
            (raw / cf.LIVE_ATTEST).unlink()                   # 同じ回の確かめた事実の無い採取＝切り出しが断る
            return rc
        rc, said, tmp = self.main("--once", run=FakeRun(world(), after_probe=drop_attest))
        self.assertEqual(rc, 1, said)
        raws = found(tmp, probe_cli.CAPTURE_PREFIX)
        self.assertEqual(len(raws), 1)
        self.assertTrue((raws[0] / "agents.json").is_file())  # 規則を直して同じ採取で撮り直せる
        self.assertEqual(found(tmp, sw.CANDIDATE_PREFIX), [])
        self.assertIn("匿名化が断った", said)

    def test_a_candidate_without_the_shape_is_not_used(self):
        """候補に形が残らない・木と一覧が合わない回は 1 回だけ取り直し、それでも同じなら 1（候補は 2 つとも残す・生の採取は無い）。"""
        for label, cap, reason in (("部屋の子が採る間に消えた", world(room=False), "部屋の子 が残らなかった"),
                                   ("一覧に載らない会話が木に居る", world(extra_claude=True), "木と一覧が合わない")):
            with self.subTest(label):
                run = FakeRun(cap)
                rc, said, tmp = self.main("--once", run=run)
                self.assertEqual(rc, 1, said)
                self.assertEqual(said.count(reason), 2, said)
                self.assertEqual(said.count("1 回だけ取り直す"), 1, said)
                self.assertEqual([tool for tool, _ in run.calls], ["probe_cli.py", "capture_fixture.py"] * 2)
                self.assertEqual(found(tmp, probe_cli.CAPTURE_PREFIX), [])
                self.assertEqual(len(found(tmp, sw.CANDIDATE_PREFIX)), 2)

    def test_a_retry_after_the_moment_passes_is_used(self):
        """1 回目は木と一覧の途中（起動の瞬間）・取り直しの回は揃う → 0。取り直す前に --interval 秒眠る。"""
        for label, first in (("部屋の子が採る間に消えた", world(room=False)), ("起動の途中", world(extra_claude=True))):
            with self.subTest(label):
                run = FakeRun([first, world()])
                tmp = Path(tempfile.mkdtemp(dir=self.base))
                clock, lines = Clock(), []
                rc = sw.main(["--once", "--interval", "7"], reader=FakeReader(room=[(7,)]), run=run, clock=clock,
                             sleep=clock.sleep, tmp=tmp, log=lines.append)
                said = "\n".join(lines)
                self.assertEqual(rc, 0, said)
                self.assertEqual(clock.sleeps, [7.0, 7.0])           # 見張りの 2 回目の前と、取り直しの前
                self.assertIn("✓ 候補", said)
                cands = found(tmp, sw.CANDIDATE_PREFIX)
                self.assertEqual(len(cands), 2)                       # 名前は時計で別（同じ置き場を上書きしない）
                self.assertEqual(found(tmp, probe_cli.CAPTURE_PREFIX), [])

    def test_refusals_are_not_retried(self):
        """probe と匿名化の断りは取り直さない（同じ事をしても揃わない・生の採取を増やさない）。"""
        broken = dict(world(), agents=probe_cli.Res(0, b"[]", b"", "", 0.1))
        def drop_attest(raw, rc):
            (raw / cf.LIVE_ATTEST).unlink()
            return rc
        for label, run in (("probe が断った", FakeRun(broken)), ("匿名化が断った", FakeRun(world(), after_probe=drop_attest))):
            with self.subTest(label):
                rc, said, _tmp = self.main("--once", run=run)
                self.assertEqual(rc, 1, said)
                self.assertEqual(run.probes, 1)
                self.assertNotIn("取り直す", said)

    def test_a_given_out_is_retried_next_to_it(self):
        """--out を渡された回の取り直しは <out>-2 へ（前の候補を上書きしない）。"""
        tmp = Path(tempfile.mkdtemp(dir=self.base))
        out = self.base / "cand"
        clock, lines = Clock(), []
        rc = sw.main(["--once", "--out", str(out)], reader=FakeReader(room=[(7,)]), run=FakeRun([world(room=False), world()]),
                     clock=clock, sleep=clock.sleep, tmp=tmp, log=lines.append)
        self.assertEqual(rc, 0, "\n".join(lines))
        self.assertEqual(sorted(p.name for p in self.base.iterdir() if p.name.startswith("cand")), ["cand", "cand-2"])
        self.assertEqual(sw.candidate_facts(self.base / "cand-2")["room"], 1)

    def test_keep_raw_is_passed_to_the_cutter(self):
        run = FakeRun(world())
        rc, said, tmp = self.main("--once", "--keep-raw", run=run)
        self.assertEqual(rc, 0, said)
        self.assertIn("--keep-raw", run.calls[1][1])
        raws = found(tmp, probe_cli.CAPTURE_PREFIX)
        self.assertEqual(len(raws), 1)
        self.assertTrue((raws[0] / cf.LIVE_ATTEST).is_file())


class ExitCodeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shape-watch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def rc(self, *argv, tmp=None, reader=None, clock=None):
        clock, lines = clock or Clock(), []
        reader = reader or FakeReader(room=[(7,)], waiting=[("s",)])      # 先へ進めば採れる形＝断りが外れたら子を起こす
        with contextlib.redirect_stderr(io.StringIO()):                    # argparse の使い方の文は捨てる
            return sw.main(list(argv), reader=reader, run=forbid, clock=clock, sleep=clock.sleep, tmp=tmp or self.tmp,
                           log=lines.append)

    def test_absent_is_3(self):
        self.assertEqual(self.rc("--once", reader=FakeReader(room=[()])), 3)
        evening = Clock(start=datetime.datetime(2026, 11, 24, 22, 0).timestamp())
        self.assertEqual(self.rc("--until", "22:05", reader=FakeReader(room=[()]), clock=evening), 3)
        self.assertEqual(evening.t, datetime.datetime(2026, 11, 24, 22, 5).timestamp())

    def test_usage_errors_are_2_and_start_nothing(self):
        full = self.tmp / "full"
        full.mkdir()
        (full / "x").write_text("x", encoding="utf-8")
        afile = self.tmp / "afile"
        afile.write_text("x", encoding="utf-8")
        base = ROOT / "tests" / "artifacts" / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        inside = Path(tempfile.mkdtemp(prefix="shape-watch-", dir=base))
        self.addCleanup(shutil.rmtree, inside, True)
        cases = (((), None), (("--once", "--until", "10:00"), None), (("--once", "--want", "room,nope"), None),
                 (("--until", "24:00"), None), (("--until", "7"), None), (("--once", "--interval", "0"), None),
                 (("--once", "--interval", "nan"), None), (("--once", "--grace-min", "-1"), None),
                 (("--once", "--out", str(inside / "cand")), None),          # 候補の置き場がリポジトリの中
                 (("--once", "--out", str(full)), None),                     # 空でない
                 (("--once", "--out", str(afile)), None),                    # フォルダでない
                 (("--once", "--out", str(self.tmp / "cand")), inside),     # 一時フォルダがリポジトリの中（置き場は外）
                 (("--once", "--claude", str(self.tmp / "no-such-claude")), None))
        for argv, tmp in cases:
            with self.subTest(argv=argv, tmp=tmp):
                self.assertEqual(self.rc(*argv, tmp=tmp), 2)
        self.assertEqual(list(inside.iterdir()), [])                        # リポジトリの中に採取を作っていない
        self.assertFalse((self.tmp / "cand").exists())

    def test_until_is_the_next_such_time(self):
        evening = datetime.datetime(2026, 11, 24, 22, 0).timestamp()
        self.assertEqual(sw.deadline_of("23:30", evening), datetime.datetime(2026, 11, 24, 23, 30).timestamp())
        self.assertEqual(sw.deadline_of("01:00", evening), datetime.datetime(2026, 11, 25, 1, 0).timestamp())
        self.assertEqual(sw.deadline_of("22:00", evening), datetime.datetime(2026, 11, 25, 22, 0).timestamp())
        self.assertEqual(sw.deadline_of("7:05", evening), datetime.datetime(2026, 11, 25, 7, 5).timestamp())
        for bad in ("24:00", "23:60", "2330", "", None, "ab:cd"):
            self.assertIsNone(sw.deadline_of(bad, evening))


class ApplyTest(unittest.TestCase):
    """--apply を一時の写し先で回す（本物の tests/fixtures/live と server/cli_attest.json は読むだけ）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shape-watch-apply-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cand = self.tmp / "cand"                       # 候補＝今のフィクスチャと attest の写し（揃った正しい候補）
        self.cand.mkdir()
        for name in cf.LIVE_FILES:
            shutil.copyfile(cf.LIVE_DIR / name, self.cand / name)
        shutil.copyfile(cf.LIVE_SERVER_ATTEST, self.cand / cf.LIVE_ATTEST_OUT)
        self.live = self.tmp / "live"                       # 写し先（本物の代わり）＝前の採取に見立てた中身
        self.live.mkdir()
        for name in cf.LIVE_FILES:
            (self.live / name).write_text("old " + name, encoding="utf-8")
        (self.tmp / "server").mkdir()
        self.attest = self.tmp / "server" / "cli_attest.json"
        self.attest.write_text("old attest", encoding="utf-8")
        self.lines = []

    def apply(self, cand=None, live=None):
        return sw.apply_candidate(cand or self.cand, live or self.live, self.attest, self.lines.append)

    def dests(self):
        """写し先の中身（名前ごと＝一時ファイルの残りも見える）。"""
        out = {p.name: p.read_bytes() for p in self.live.iterdir()}
        out.update({"server/" + p.name: p.read_bytes() for p in self.attest.parent.iterdir()})
        return out

    def variant(self, name):
        path = self.tmp / name
        shutil.copytree(self.cand, path)
        return path

    def test_apply_copies_both_sides(self):
        self.assertEqual(self.apply(), 0, self.lines)
        want = {name: (self.cand / name).read_bytes() for name in cf.LIVE_FILES}
        want["server/cli_attest.json"] = (self.cand / cf.LIVE_ATTEST_OUT).read_bytes()
        self.assertEqual(self.dests(), want)
        self.assertIn("tests.test_live_contract", "\n".join(self.lines))

    def test_after_apply_names_real_tests(self):
        for name in sw.AFTER_APPLY:
            self.assertTrue((ROOT / (name.replace(".", "/") + ".py")).is_file(), name)

    def test_apply_refuses_an_incomplete_candidate(self):
        before = self.dests()
        for name in sw.CANDIDATE_FILES:
            with self.subTest(name=name):
                cand = self.variant("no-" + name)
                (cand / name).unlink()
                self.assertEqual(self.apply(cand), 2)
                self.assertEqual(self.dests(), before)

    def test_apply_refuses_odd_candidates(self):
        before = self.dests()
        extra = self.variant("extra")
        (extra / "notes.txt").write_text("x", encoding="utf-8")
        linked = self.variant("linked")
        (linked / "ps.txt").unlink()
        (linked / "ps.txt").symlink_to(self.cand / "ps.txt")
        broken = self.variant("broken")
        (broken / "agents.json").write_text("{broken", encoding="utf-8")
        null = self.variant("null")
        doc = json.loads((null / cf.LIVE_ATTEST_OUT).read_text(encoding="utf-8"))
        doc["lsof"]["version"] = None
        (null / cf.LIVE_ATTEST_OUT).write_text(json.dumps(doc), encoding="utf-8")
        for label, cand in (("知らない物", extra), ("リンク", linked), ("読めない JSON", broken), ("置けない値", null)):
            with self.subTest(label):
                self.assertEqual(self.apply(cand), 2)
                self.assertEqual(self.dests(), before)
        self.assertEqual(self.apply(self.cand, live=self.cand), 2)            # 写し先そのもの
        self.assertEqual(self.dests(), before)

    def test_apply_refuses_an_unreadable_destination(self):
        (self.live / "agents.json").unlink()
        (self.live / "agents.json").mkdir()                 # 読めない写し先＝元へ戻せないので、どれも書かない
        files = {p.name: p.read_bytes() for p in self.live.iterdir() if p.is_file()}
        self.assertEqual(self.apply(), 2)
        self.assertEqual({p.name: p.read_bytes() for p in self.live.iterdir() if p.is_file()}, files)
        self.assertEqual(self.attest.read_bytes(), b"old attest")
        self.assertEqual(sorted(p.name for p in self.live.iterdir()), sorted(cf.LIVE_FILES))   # 一時ファイルを残さない

    def test_apply_never_leaves_one_side(self):
        before = self.dests()
        real_copy, real_replace = sw._copy, sw._replace

        def failing(real, at):
            calls = []

            def call(*args):
                calls.append(args)
                if len(calls) == at:
                    raise OSError("書けない")
                return real(*args)
            return call
        for label, patch in (("写しの 7 本目で失敗", mock.patch.object(sw, "_copy", failing(real_copy, 7))),
                             ("名前の替えの 3 本目で失敗", mock.patch.object(sw, "_replace", failing(real_replace, 3)))):
            with self.subTest(label), patch:
                self.assertEqual(self.apply(), 1)
                self.assertEqual(self.dests(), before)

    def test_cli_apply_uses_the_module_destinations(self):
        lines = []
        with mock.patch.object(sw, "LIVE_DIR", self.live), mock.patch.object(sw, "SERVER_ATTEST", self.attest):
            before = self.dests()
            self.assertEqual(sw.main(["--apply", str(self.cand), "--want", "room"], log=lines.append), 2)
            self.assertEqual(self.dests(), before)
            self.assertEqual(sw.main(["--apply", str(self.cand)], log=lines.append), 0, lines)
        self.assertEqual((self.live / "agents.json").read_bytes(), (self.cand / "agents.json").read_bytes())
        self.assertEqual(self.attest.read_bytes(), (self.cand / cf.LIVE_ATTEST_OUT).read_bytes())

    def test_cli_apply_refusal_touches_nothing_real(self):
        real = {p: p.read_bytes() for p in [cf.LIVE_DIR / name for name in cf.LIVE_FILES] + [cf.LIVE_SERVER_ATTEST]}

        def restore():                                      # 守りが壊れた回でも、本物のフィクスチャと attest を残さない
            for path, data in real.items():
                if not path.is_file() or path.read_bytes() != data:
                    path.write_bytes(data)
        self.addCleanup(restore)
        cand = self.variant("half")
        (cand / cf.LIVE_ATTEST_OUT).unlink()
        self.assertEqual(sw.main(["--apply", str(cand)], log=self.lines.append), 2)
        self.assertEqual({p: p.read_bytes() for p in real}, real)
        self.assertEqual(sorted(p.name for p in cf.LIVE_DIR.iterdir()), sorted(cf.LIVE_FILES))


if __name__ == "__main__":
    unittest.main()
