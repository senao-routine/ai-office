# -*- coding: utf-8 -*-
"""実物の CLI の形の契約（R144-M3-S0a・正本= docs/session-identity.md）。フィクスチャは tests/fixtures/live/（匿名化済み）。

  ① parse_live は実物の形の一覧を 0 件にしない（interactive の行は全部 rows に入り、bad 0・ok）。
     フィクスチャ自身が実物の形（interactive に pid があり state が無い・background に pid が無い）であることも固定する
     ＝旧い合成の形に差し替わっても契約テストが「0 件のまま緑」にならない
     R144-M3-S1b: overlay の索引 parse_agents_json（parse_live の薄い写し）も実物の形を 0 件にしない（0 件なら赤）。
     待っている行が今の採取に居なければ、前の採取に記録された形を 1 行に当てて見る（tests/_live_recorded.py の waiting_rows）
  ② 旧い合成の形（S1b の前の tests/fixtures/claude_bg/agents.json＝今は試験の中の OLD_SHAPE）は「寛容さの確認」1 件だけ:
     余分な鍵があっても行を落とさない（claude_bg/agents.json は S1b で実物の形へ替えた）
  ③ 形の契約を破る行は bad・知らない種類は unknown_kind（bad にしない）・重複は dups・壊れた入力は理由コード（例外を出さない）
  ④ ps の木: expected_rows の pid の集合＝一覧の interactive の行の pid の集合（実物の採取で差 0）・規則の各場合
     （2026-11-24〜: tty を問わない・空白を含む道筋の claude〔デスクトップアプリの中の会話〕も読む・1 回きりの旗は外す。
     今の採取に居ない部屋の子は、前の採取に記録された形を部屋の本体の下へ足して見る＝tests/_live_recorded.py・
     実物の部屋の子が居る採取では足さずに実物の行を見る。裏の会話のプロセス〔bg-spare・bg-pty-host＝U15 の記録された形〕は数えない）
  ⑤ comm の列は 16 字で切れる（tmux のサーバーの basename が tmux でない）＝種類は args の先頭語で決める
  ⑥ 登録簿の procStart＝ps の lstart（UTC）・sessionId は一覧の行と一致
  ⑦ 印の lsof（U9）: 開かれていない印も無い印も終了コード 1・無い印だけ標準エラー・混ぜると 1 でも開いている物は出る
  ⑧ 自己申告の抜粋（版と effort の列）・server/cli_attest.json の骨（null なし・真偽と数値と版だけ）。
     attest とフィクスチャは同じ採取の回の値（行数・版・登録簿・effort の列・models と ultra の無い数・
     interactive_minus_expected_rows がフィクスチャから数えた値と型ごと一致＝片方だけ撮り直すと赤）
  ⑨ 採取 → 切り出しの対（合成の採取）: probe_cli.py --capture は rc 0 の回だけ採取に attest.json（--write-attest と同じ中身・
     0600）を書く／capture_fixture.py --kind live はフィクスチャと attest を対で書き（--out を別に指したら <out>/cli_attest.json）、
     attest が無い・置けない値・採取から数え直した値と合わない・漏れ、はどれも断って何も書かない
  ⑩ 生の採取の後始末（2026-11-24）: 書き出しが全部済んだら、生の採取だと分かる採取先（リンクでない・リポジトリの外・名前が
     aioffice-probe- で始まる・書き出し先を中に持たない・中が probe_cli の書く物だけ）をその場で消す。どれかが外れた回・--keep-raw・
     断った回は 1 つも消さない（外れた回は理由を 1 行）
"""
import contextlib
import copy
import datetime
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
LIVE = ROOT / "tests" / "fixtures" / "live"
# S1b の前の合成の形（interactive に state・background に pid と status・sid が uuid でない）。寛容さの確認だけに使う
OLD_SHAPE = [
    {"cwd": "/fixture/project", "kind": "background", "startedAt": 1699999400000, "id": "b0000001", "state": "working",
     "pid": 456, "status": "running", "waitingFor": "", "sessionId": "session-launch-1", "name": "fixture-bot"},
    {"cwd": "/fixture/interactive", "kind": "interactive", "startedAt": 1699999500000, "id": "i0000001", "state": "blocked",
     "pid": 789, "status": "idle", "waitingFor": "input needed", "sessionId": "session-interactive-1",
     "name": "fixture-interactive"},
]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import _live_recorded as recorded  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location(name + "_contract", ROOT / "server" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scb = _load("source_claude_bg")
sp = _load("source_procs")
import capture_fixture as cf  # noqa: E402
import probe_cli  # noqa: E402

KNOWN_EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}
SERVER_ATTEST = ROOT / "server" / "cli_attest.json"


def text(name):
    return (LIVE / name).read_text(encoding="utf-8")


def raw_rows():
    return json.loads(text("agents.json"))


def fixture_facts(folder):
    """フィクスチャ（folder の 6 ファイル）から数えた、attest と同じ意味の値（鍵は attest の道筋・数え方は probe_cli.attest_of と同じ）。"""
    def read(name):
        return (Path(folder) / name).read_text(encoding="utf-8")
    rows = [r for r in json.loads(read("agents.json")) if isinstance(r, dict)]
    live = scb.parse_live(read("agents.json"))
    tree = sp.parse_ps(read("ps.txt"))
    listed = frozenset(r.pid for r in live.rows if r.kind == "interactive")
    sids = {r.pid: r.sid for r in live.rows}
    registry = [e for e in json.loads(read("registry.json")) if isinstance(e, dict)]
    start_ok = [e for e in registry if e.get("pid") in tree
                and " ".join(str(e.get("procStart", "")).split()) == " ".join(tree[e["pid"]].lstart.split())]
    sid_ok = [e for e in registry if e.get("sessionId") == sids.get(e.get("pid"))]
    report = json.loads(read("self_report.json"))
    models = report["codex"]["models"]
    return {
        "claude/version": report["claude"]["version"],
        "claude/agents_json/interactive_rows": sum(1 for r in rows if r.get("kind") == "interactive"),
        "claude/agents_json/background_rows": sum(1 for r in rows if r.get("kind") == "background"),
        "claude/agents_json/unknown_kind_rows": live.unknown_kind,
        "claude/agents_json/interactive_minus_expected_rows": len(listed) - len(sp.expected_rows(tree)),
        "claude/registry/json_per_interactive_row": len(registry) == len(listed) > 0,
        "claude/registry/proc_start_equals_ps_lstart": len(start_ok) == len(registry) > 0,
        "claude/registry/session_id_equals_agents_row": len(sid_ok) == len(registry) > 0,
        "claude/help/effort_levels": len(report["claude"]["efforts"]),
        "codex/version": report["codex"]["version"],
        "codex/models_in_cache": len(models),
        "codex/models_without_ultra": sum(1 for m in models if "ultra" not in m["efforts"]),
    }


def attest_at(doc, path):
    """attest の道筋（"claude/agents_json/interactive_rows"）の値（無ければ None）。"""
    for key in path.split("/"):
        doc = doc.get(key) if isinstance(doc, dict) else None
    return doc


def typed(values):
    """型ごと比べる形（True と 1 を同じにしない）。"""
    return {k: (type(v).__name__, v) for k, v in values.items()}


class AgentsContractTest(unittest.TestCase):
    def test_fixture_is_the_real_shape(self):
        rows = raw_rows()
        inter = [r for r in rows if r.get("kind") == "interactive"]
        back = [r for r in rows if r.get("kind") == "background"]
        self.assertTrue(inter and back)
        for row in inter:
            self.assertTrue({"kind", "pid", "sessionId", "startedAt", "cwd", "name", "status"} <= set(row))
            self.assertNotIn("state", row)                    # 旧い合成の形は interactive に state を持っていた
        for row in back:
            self.assertNotIn("pid", row)                      # 止まった台帳＝pid も status も無い
            self.assertNotIn("status", row)
            self.assertTrue({"id", "state", "sessionId"} <= set(row))
            self.assertEqual(row["id"], row["sessionId"][:8])
        waiting = [r for r in inter if r.get("status") == "waiting"]
        self.assertTrue(all(isinstance(r.get("waitingFor"), str) for r in waiting))

    def test_parse_live_keeps_every_real_row(self):
        rows = raw_rows()
        live = scb.parse_live(text("agents.json"))
        inter = [r for r in rows if r.get("kind") == "interactive"]
        self.assertTrue(live.ok)
        self.assertEqual((live.why, live.bad, live.unknown_kind, live.dups), ("", 0, 0, frozenset()))
        self.assertGreater(len(live.rows), 0)
        self.assertEqual({(r.pid, r.sid) for r in live.rows}, {(r["pid"], r["sessionId"]) for r in inter})
        self.assertEqual(live.ledger, len(rows) - len(inter))
        self.assertEqual(scb.parse_live(text("agents.json").encode("utf-8")), live)   # bytes でも同じ
        self.assertEqual(scb.parse_live(rows), live)                                   # 読み取り済みの list でも同じ
        for row in live.rows:
            self.assertIsInstance(row, scb.Row)
            self.assertEqual(row.kind, "interactive")
            self.assertTrue(scb._UUID_RE.match(row.sid))
            self.assertIsInstance(row.startedAt, float)
            self.assertLess(row.startedAt, 10 ** 11)                                   # 秒（ミリ秒でない）
            self.assertLessEqual(len(row.waitingFor), scb.LIVE_WAITING_MAX)
        self.assertEqual(scb.parse_live(text("agents.json"), at=12.5).at, 12.5)

    def test_old_synthetic_shape_is_tolerated_once(self):
        """寛容さの確認（1 件だけ）: 旧い合成の形（interactive に state・background に pid）でも行を 0 件にしない。"""
        live = scb.parse_live(json.dumps(OLD_SHAPE))
        self.assertEqual({r.kind for r in live.rows}, {"interactive", "background"})
        self.assertEqual(len(live.rows), 2)
        self.assertEqual((live.ok, live.why, live.bad), (False, "bad_row", 1))         # sid が uuid でない＝形の合図

    def test_overlay_index_keeps_every_real_interactive_row(self):
        """R144-M3-S1b: overlay の索引（parse_agents_json）は実物の形を 0 件にしない＝interactive の行は全部入る（0 件なら赤）。
        master の旧い版は state と pid の両方を求め、実物の一覧（interactive に state が無い）を 0 件に落としていた。
        待っている行が今の採取に居なければ、前の採取に記録された形（status と waitingFor）を 1 行に当てる（居れば実物のまま）。"""
        rows, waiting = recorded.waiting_rows(raw_rows())
        index = scb.parse_agents_json(json.dumps(rows))
        inter = {r["sessionId"]: r for r in rows if r.get("kind") == "interactive"}
        self.assertGreater(len(index), 0)
        self.assertEqual(set(index), set(inter))                       # pid の無い background（台帳）は入らない
        self.assertEqual(index, scb.parse_agents_json(rows))           # 読み取り済みの list でも同じ
        self.assertEqual(index, {r.sid: index[r.sid] for r in scb.parse_live(rows).rows})   # parse_live の行と同じ集合
        for sid, row in inter.items():
            entry = index[sid]
            self.assertEqual((entry["kind"], entry["pid"], entry["status"]), ("interactive", row["pid"], row["status"]))
            self.assertIs(entry["waiting"], row["status"] == "waiting" or bool(row.get("waitingFor")))
            self.assertNotIn("name", entry)                            # 名前は索引に入れない（中継へ写しようがない）
        self.assertTrue(waiting)                                       # 待っている行がある＝overlay の枝が働く形
        self.assertEqual({sid for sid, e in index.items() if e["waiting"]}, waiting)

    def test_contract_breaks_are_counted_not_raised(self):
        good = raw_rows()
        first = next(i for i, r in enumerate(good) if r.get("kind") == "interactive")
        n_rows = len(scb.parse_live(good).rows)

        def variant(**change):
            rows = [dict(r) for r in good]
            for key, value in change.items():
                if value is KeyError:
                    rows[first].pop(key, None)
                else:
                    rows[first][key] = value
            return scb.parse_live(rows)
        for change, rows_left in (({"pid": KeyError}, n_rows - 1), ({"pid": True}, n_rows - 1), ({"pid": -3}, n_rows - 1),
                                  ({"sessionId": "not-a-uuid"}, n_rows), ({"startedAt": "1"}, n_rows),
                                  ({"startedAt": 1.5}, n_rows), ({"startedAt": KeyError}, n_rows)):
            with self.subTest(change=sorted(change)):
                live = variant(**change)
                self.assertEqual((live.ok, live.why, live.bad, len(live.rows)), (False, "bad_row", 1, rows_left))
        live = variant(status=KeyError)                       # 起動直後は status が無い＝形の破れではない
        self.assertTrue(live.ok)
        self.assertEqual({r.pid: r.status for r in live.rows}[good[first]["pid"]], "")
        sid = good[first]["sessionId"]
        unknown = scb.parse_live(good + [{"kind": "remote", "sessionId": sid, "pid": 7}, {"kind": None}])
        self.assertEqual((unknown.ok, unknown.bad, unknown.unknown_kind, unknown.unknown_kind_sids),
                         (True, 0, 2, frozenset([sid])))
        dup = scb.parse_live(good + [dict(good[first], pid=good[first]["pid"] + 100000)])
        self.assertEqual(dup.dups, frozenset([sid]))
        running_bg = dict(next(r for r in good if r.get("kind") == "background"), pid=4242)
        live = scb.parse_live(good + [running_bg])
        self.assertIn(("background", 4242), {(r.kind, r.pid) for r in live.rows})
        self.assertEqual(live.ledger, scb.parse_live(good).ledger)
        self.assertEqual(scb.parse_live(good + ["junk"]).bad, 1)
        for raw, why in (("{broken", "not_json"), (b"\xff\xfe", "not_json"), ('{"a": 1}', "not_list"), (None, "not_list"),
                         (42, "not_list"), ("[" * 100000, "not_json"), (b"[" + b" " * (scb.LIVE_MAX_BYTES + 1) + b"]", "too_big")):
            with self.subTest(why=why):
                live = scb.parse_live(raw)
                self.assertEqual((live.ok, live.why, live.rows), (False, why, ()))


class TreeContractTest(unittest.TestCase):
    def setUp(self):
        self.tree = sp.parse_ps(text("ps.txt"))
        self.live = scb.parse_live(text("agents.json"))

    def test_expected_rows_equals_interactive_rows(self):
        interactive = frozenset(r.pid for r in self.live.rows if r.kind == "interactive")
        self.assertGreater(len(interactive), 0)
        self.assertEqual(sp.expected_rows(self.tree), interactive)

    def test_fixture_covers_each_case_of_the_rule(self):
        """実物の採取が規則の各場合を持つ（tty なしの Chrome 連携の口は外れ、道筋に空白のある tty なしの会話は入る）。
        部屋の子は今の採取に居ない（電話から部屋を使っていない時刻）＝前の採取に記録された形を部屋の本体の下へ足して見る。"""
        lines, added = recorded.room_children(self.tree)
        tree = sp.parse_ps(text("ps.txt") + "\n" + "\n".join(lines))
        expected = sp.expected_rows(tree)

        def pids(source, pred):
            return {pid for pid, p in source.items() if sp.claude_rest(p.args) is not None and pred(p, sp.claude_rest(p.args))}
        room_body = pids(self.tree, lambda p, rest: rest[:1] == ("remote-control",))
        room_child = pids(tree, lambda p, rest: "--print" in rest and "--sdk-url" in rest)
        remote_flag = pids(self.tree, lambda p, rest: "--remote-control" in rest and rest[:1] != ("remote-control",))
        chrome = pids(self.tree, lambda p, rest: "--chrome-native-host" in rest and not sp.has_tty(p))
        spaced = pids(self.tree, lambda p, rest: p.name not in sp.CLAUDE_NAMES and not sp.has_tty(p))
        self.assertTrue(added)
        for name, group, inside in (("部屋の本体", room_body, False), ("部屋の子（記録された形）", room_child, True),
                                    ("--remote-control 付きの対話", remote_flag, True),
                                    ("tty なしの Chrome 連携の口", chrome, False),
                                    ("道筋に空白のある tty なしの会話（デスクトップアプリの中）", spaced, True)):
            with self.subTest(case=name):
                self.assertTrue(group)
                self.assertEqual(group <= expected if inside else not (group & expected), True)
        with self.subTest(case="空白の道筋の会話は一覧の行にも居る"):
            listed = frozenset(r.pid for r in self.live.rows if r.kind == "interactive")
            self.assertTrue(spaced <= listed)
            self.assertTrue(all(self.tree[pid].args.split(" -", 1)[0].count(" ") for pid in spaced))   # 道筋に空白を保つ

    def test_rule_on_synthetic_lines(self):
        lstart = "Mon Jan  1 00:00:00 2001"
        lines = [(10, "ttys001", "claude --remote-control"), (11, "ttys001", "claude remote-control --spawn"),
                 (12, "ttys001", "/x/claude.exe --print --sdk-url u"), (13, "??", "/x/claude.exe --chrome-native-host"),
                 (14, "ttys002", "claude agents"), (15, "ttys003", "claude mcp list"), (16, "ttys004", "claude"),
                 (17, "??", "claude"), (18, "ttys005", "/x/claude.exe --chrome-native-host"),
                 (19, "ttys006", "/x/clauder --remote-control"), (20, "ttys007", "zsh -c claude"),
                 # tty なしの会話: launchd が起こす -p・デスクトップアプリの中の会話（実行ファイルの道筋に空白）
                 (21, "??", "/x/claude -p --output-format json"),
                 (22, "??", "/x/App Support/claude --output-format stream-json --verbose --input-format stream-json"),
                 (23, "??", "/x/App Support/claude.exe"),
                 (24, "??", "/x/my agents dir/claude --model m"),          # 道筋の切れ端（agents）をサブコマンドと取り違えない
                 # 会話でない物: 空白の道筋の Chrome 連携の口・1 回きりの旗（常駐と道具が tty なしで起こす）
                 (25, "??", "/x/App Support/claude --chrome-native-host"),
                 (26, "??", "/x/claude --version"), (27, "??", "claude -v"), (28, "ttys008", "claude --help"),
                 (29, "??", "/x/claude.exe -h"), (30, "??", "/x/App Support/claude --version"),
                 (31, "??", "/x/App Support/claude agents --json")]
        tree = sp.parse_ps("\n".join("%5d %5d %-8s %s     %s" % (pid, 1, tty, lstart, args) for pid, tty, args in lines))
        self.assertEqual(sp.expected_rows(tree), frozenset([10, 12, 16, 17, 21, 22, 23, 24]))

    def test_background_session_processes_are_not_interactive_rows(self):
        """U15（2026-11-27・記録された形＝tests/_live_recorded.py の bg_session）: 裏の会話のプロセス（claude bg-spare〔tty あり・一覧の
        background の行の pid〕・その親の bg-pty-host・daemon の予備の 1 組）は interactive の行ではない＝expected_rows に数えない
        （数えるとカナリアが裏の会話 1 本で +4 で赤）。一覧に載らない候補の表（_candidate）は変えない＝tty の bg-spare は一覧の行に
        載っている間だけ候補から外れる（載らなければ止める側）。場所の札は bg（祖先の claude.exe daemon）。"""
        si = _load("session_identity")
        bg = recorded.bg_session(self.tree, "0b0e0000-0000-4000-8000-000000000090")
        tree = sp.parse_ps(text("ps.txt") + "\n" + "\n".join(bg["lines"]))
        live = scb.parse_live(json.dumps(json.loads(text("agents.json")) + [bg["row"]]))
        self.assertTrue(live.ok)
        interactive = frozenset(r.pid for r in live.rows if r.kind == "interactive")
        self.assertEqual(sp.expected_rows(tree), interactive, "裏の会話のプロセスを interactive の行に数えた（カナリアが +4）")
        p = bg["pids"]
        self.assertEqual({r.pid for r in live.rows if r.kind == "background"}, {p["spare"]})
        self.assertEqual(sp.unlisted_candidates(tree, live.rows, float("inf")), (), "一覧に載っている tty の bg-spare を候補にした")
        self.assertEqual(sp.unlisted_candidates(tree, self.live.rows, float("inf")), (p["spare"],),
                         "一覧に載らない tty の bg-spare を候補から外した（止める側でない）")
        for role in ("spare", "host", "idle_spare", "idle_host"):
            with self.subTest(role=role):
                self.assertEqual(si.where_label(tree, p[role]), "bg")

    def test_claude_rest_reads_the_executable_with_spaces(self):
        """実行ファイルの後ろの語（サブコマンドと旗を見る所）。先頭語の basename が claude でなければ、最初の「 -」より前を
        実行ファイルと読む（道筋に空白を含む実行ファイル）。Proc.name（先頭語の basename）は変えない。"""
        cases = {"claude": (), "claude agents --json": ("agents", "--json"), "/x/claude.exe -p": ("-p",),
                 "/x/App Support/claude --model m --verbose": ("--model", "m", "--verbose"),
                 "/x/App Support/claude": (), "/x/my agents dir/claude -p": ("-p",),
                 "/x/clauder -p": None, "zsh -c claude": None, "/x/App Support/claude agents": None, "": None, None: None}
        for args, rest in cases.items():
            with self.subTest(args=args):
                self.assertEqual(sp.claude_rest(args), rest)
        spaced = sp.parse_ps("  5   1 ??       Mon Jan  1 00:00:00 2001     /x/App Support/claude --verbose\n")[5]
        self.assertEqual(spaced.name, "App")                                       # 先頭語の basename のまま
        self.assertEqual(sp.claude_rest(spaced.args), ("--verbose",))

    def test_parse_ps_shape(self):
        long_args = "claude " + "--x " * 200
        tree = sp.parse_ps("  5   1 ttys001  Mon Jan  1 00:00:00 2001     %s\n"
                           "bad line\n  x   1 ?? Mon Jan 1 00:00:00 2001 a\n  6   1 ??       Mon Jan  1 00:00:00 2001\n"
                           "  7   1 ??       Mon Jan  1 00:00:00 2001     /opt/homebrew/bin/tmux -L s\n" % long_args)
        self.assertEqual(sorted(tree), [5, 6, 7])
        self.assertEqual(len(tree[5].args), sp.ARGS_MAX)
        self.assertEqual((tree[5].name, tree[6].name, tree[6].args, tree[7].name), ("claude", "", "", "tmux"))
        self.assertEqual(tree[5].lstart, "Mon Jan 1 00:00:00 2001")
        self.assertEqual(sp.parse_ps(b"  5   1 ttys001  Mon Jan  1 00:00:00 2001     claude\n")[5].name, "claude")
        self.assertEqual(sp.parse_ps(None), {})
        self.assertEqual(sp.PS_ENV["TZ"], "UTC")
        self.assertEqual(sp.PS_ENV["LC_ALL"], "C")

    def test_comm_is_cut_at_16_so_kind_comes_from_args(self):
        lines = probe_cli._comm_lines(text("ps_comm.txt"))
        self.assertTrue(lines)
        self.assertTrue(all(len(comm) <= 16 for _, comm, _ in lines))
        tmux = [(comm, args) for _, comm, args in lines if sp.proc_name(args) == "tmux"]
        self.assertTrue(tmux)
        for comm, args in tmux:
            self.assertEqual(len(comm), 16)
            self.assertNotEqual(os.path.basename(comm), "tmux")

    def test_registry_matches_tree_and_rows(self):
        sids = {r.pid: r.sid for r in self.live.rows}
        registry = json.loads(text("registry.json"))
        self.assertEqual({e["pid"] for e in registry}, set(sids))
        for entry in registry:
            self.assertEqual(" ".join(entry["procStart"].split()), " ".join(self.tree[entry["pid"]].lstart.split()))
            self.assertEqual(entry["sessionId"], sids[entry["pid"]])


class RecordedShapesTest(unittest.TestCase):
    """今の採取に居ない形を記録された形で足す道（tests/_live_recorded.py）: 居なければ足す・居れば足さずに実物を返す（合成の木と一覧）。
    次の採取で部屋の子や待っている行が入っても、足した行と実物が重なって試験が空振りしない。"""
    LSTART = "Mon Jan  1 00:00:00 2001"
    BODIES = [(1, 0, "??", "/sbin/launchd"), (10, 1, "??", "/opt/homebrew/bin/tmux"),
              (11, 10, "ttys001", "/bin/bash"), (12, 11, "ttys001", "/x/claude remote-control --spawn"),
              (13, 10, "ttys002", "/bin/bash"), (14, 13, "ttys002", "/x/claude remote-control --spawn"),
              (15, 10, "ttys003", "/bin/bash"), (16, 15, "ttys003", "/x/claude remote-control --spawn")]

    def tree(self, *extra):
        return sp.parse_ps("\n".join("%5d %5d %-8s %s     %s" % (pid, ppid, tty, self.LSTART, args)
                                     for pid, ppid, tty, args in self.BODIES + list(extra)))

    def test_room_children_are_added_only_when_the_tree_has_none(self):
        tree = self.tree()
        lines, pairs = recorded.room_children(tree)
        self.assertEqual(pairs, [(17, 12), (18, 14)])                 # 本体の先頭から 2 本・pid は木の最大の次から
        added = sp.parse_ps("\n".join(lines))
        for child, body in pairs:
            self.assertEqual((added[child].ppid, added[child].tty, added[child].lstart),
                             (body, tree[body].tty, tree[body].lstart))
            self.assertTrue(recorded.is_room_child(added[child]))
        # --print だけ・--sdk-url だけ・claude でない物は部屋の子でない＝足す道のまま
        near = self.tree((20, 12, "ttys001", "/x/claude.exe --print"), (21, 12, "ttys001", "/x/claude.exe --sdk-url u"),
                         (22, 12, "ttys001", "/x/node --print --sdk-url u"))
        lines, pairs = recorded.room_children(near)
        self.assertEqual((len(lines), pairs), (2, [(23, 12), (24, 14)]))

    def test_real_room_children_are_returned_instead_of_added(self):
        real = self.tree((20, 12, "ttys001", "/x/claude.exe --print --sdk-url u --resume r"),
                         (21, 16, "ttys003", "/x/App Support/claude --print --sdk-url u"))
        self.assertEqual(recorded.room_children(real), ([], [(20, 12), (21, 16)]))   # 足さない・組は実物の（子, 本体）の全部
        self.assertEqual(recorded.room_children(real, count=1), ([], [(20, 12), (21, 16)]))

    def test_bg_session_is_the_recorded_shape(self):
        """U15 の記録された形: 行の鍵・roster の worker の鍵・木の鎖（行の pid＝replPid＝tty ありの bg-spare → 親＝worker の pid＝
        tty なしの bg-pty-host → 親＝claude.exe daemon run〔ppid 1〕）・予備の 1 組は tty なし・procStart は木の lstart（UTC）と同じ字。"""
        tree = self.tree()
        bg = recorded.bg_session(tree, "0b0e0000-0000-4000-8000-000000000090")
        self.assertEqual(tuple(sorted(bg["row"])), recorded.BG_ROW_KEYS)
        early = recorded.bg_session(tree, "0b0e0000-0000-4000-8000-000000000090", state="working", pid_on_row=False)
        self.assertEqual(tuple(sorted(early["row"])), recorded.BG_EARLY_ROW_KEYS)
        self.assertEqual(tuple(sorted(bg["worker"])), recorded.BG_WORKER_KEYS)
        added, p = sp.parse_ps("\n".join(bg["lines"])), bg["pids"]
        self.assertEqual(p["daemon"], max(tree) + 1)
        self.assertEqual((bg["row"]["pid"], bg["worker"]["replPid"], bg["worker"]["pid"]), (p["spare"], p["spare"], p["host"]))
        self.assertEqual((added[p["spare"]].ppid, added[p["host"]].ppid, added[p["daemon"]].ppid), (p["host"], p["daemon"], 1))
        self.assertEqual((added[p["idle_spare"]].ppid, added[p["idle_host"]].ppid), (p["idle_host"], p["daemon"]))
        self.assertEqual([sp.has_tty(added[p[r]]) for r in ("spare", "host", "daemon", "idle_spare", "idle_host")],
                         [True, False, False, False, False])
        self.assertTrue(all(sp.claude_rest(added[pid].args) is not None for pid in p.values()))
        self.assertEqual(" ".join(bg["worker"]["procStart"].split()), added[p["host"]].lstart)

    def test_waiting_rows_use_the_real_rows_when_present(self):
        def sid(n):
            return "%08d-0000-4000-8000-%012d" % (n, n)
        rows = [{"kind": "background", "sessionId": sid(1), "id": sid(1)[:8], "state": "blocked"},
                {"kind": "interactive", "pid": 10, "sessionId": sid(2), "status": "busy"},
                {"kind": "interactive", "pid": 11, "sessionId": sid(3), "status": "idle"}]
        got, waiting = recorded.waiting_rows(rows)
        self.assertEqual(waiting, {sid(2)})                           # 居なければ先頭の interactive の行へ記録された形を当てる
        self.assertEqual({k: got[1][k] for k in ("status", "waitingFor")}, dict(recorded.WAITING_FIELDS))
        self.assertEqual((rows[1]["status"], got[0], got[2]), ("busy", rows[0], rows[2]))   # 元の一覧は変えない・ほかの行はそのまま
        rows[2] = dict(rows[2], status="waiting", waitingFor="permission prompt")
        self.assertEqual(recorded.waiting_rows(rows), (rows, {sid(3)}))        # 実物の待っている行が居れば当てない
        self.assertEqual(recorded.waiting_rows(rows[:1]), (rows[:1], set()))   # interactive の行が無ければ当てない


class MarksContractTest(unittest.TestCase):
    """U9: 印の lsof -nP -w -F pcn0 -- <印…>（使い捨ての印で採取した形）。"""

    def setUp(self):
        doc = json.loads(text("lsof_marks.json"))
        self.marks = doc["marks"]
        self.cases = {c["case"]: c for c in doc["cases"]}

    def listed(self, case):
        return {n for v in probe_cli.parse_lsof_f0(self.cases[case]["stdout"]).values() for n in v["n"]}

    def test_exit_code_alone_cannot_tell(self):
        idle, missing = self.cases["idle"], self.cases["missing"]
        self.assertEqual((idle["rc"], idle["stdout"], idle["stderr_lines"]), (1, "", 0))
        self.assertEqual((missing["rc"], missing["stdout"]), (1, ""))
        self.assertGreater(missing["stderr_lines"], 0)
        self.assertIn("No such file", missing["stderr_first"])
        self.assertEqual(self.cases["held"]["rc"], 0)
        self.assertEqual(self.listed("held"), {self.marks["held"]})
        self.assertEqual(self.cases["held+idle"]["rc"], 1)                 # 1 でも開いている印は出る
        self.assertEqual(self.listed("held+idle"), {self.marks["held"]})
        self.assertEqual(self.cases["held+held2"]["rc"], 0)
        self.assertEqual(self.listed("held+held2"), {self.marks["held"], self.marks["held2"]})
        self.assertEqual(self.cases["held+missing"]["rc"], 1)
        self.assertEqual(self.cases["held+missing"]["stderr_lines"], 1)

    def test_fields_are_nul_terminated(self):
        out = self.cases["held"]["stdout"]
        self.assertIn("\0", out)
        parsed = probe_cli.parse_lsof_f0(out)
        self.assertEqual(len(parsed), 1)
        holder = next(iter(parsed.values()))
        self.assertTrue(holder["c"])


class SelfReportAndAttestTest(unittest.TestCase):
    def test_self_report_is_version_and_efforts_only(self):
        report = json.loads(text("self_report.json"))
        self.assertEqual(set(report), {"claude", "codex"})
        self.assertEqual(set(report["claude"]), {"version", "efforts"})
        self.assertTrue(set(report["claude"]["efforts"]) <= KNOWN_EFFORTS)
        self.assertNotIn("ultra", report["claude"]["efforts"])
        for model in report["codex"]["models"]:
            self.assertEqual(set(model), {"id", "efforts"})
            self.assertRegex(model["id"], r"\Am-\d+\Z")
            self.assertTrue(set(model["efforts"]) <= KNOWN_EFFORTS)
        self.assertTrue(any("ultra" not in m["efforts"] for m in report["codex"]["models"]))   # ultra の無い行がある

    def test_attest_skeleton(self):
        doc = json.loads((ROOT / "server" / "cli_attest.json").read_text(encoding="utf-8"))
        self.assertEqual(probe_cli.attest_problems(doc), [])                  # null なし・真偽／数値／版だけ
        self.assertEqual(doc["schema"], 1)
        agents = doc["claude"]["agents_json"]
        self.assertIs(agents["interactive_rows_have_pid"], True)
        self.assertIs(agents["interactive_rows_have_state"], False)
        self.assertIs(agents["background_rows_have_pid"], False)
        self.assertLessEqual(abs(agents["interactive_minus_expected_rows"]), 1)
        for key in ("proc_start_equals_ps_lstart", "session_id_equals_agents_row"):
            self.assertIs(doc["claude"]["registry"][key], True)
        self.assertEqual(doc["ps"]["comm_column_chars"], 16)
        self.assertIs(doc["ps"]["lstart_localized_without_c_locale"], True)
        self.assertEqual((doc["lsof"]["unopened_mark_rc"], doc["lsof"]["missing_mark_rc"]), (1, 1))
        self.assertIs(doc["lsof"]["unopened_mark_stderr"], False)
        self.assertIs(doc["lsof"]["missing_mark_stderr"], True)
        self.assertIs(doc["lsof"]["mixed_marks_lists_opener"], True)
        # フィクスチャと矛盾しない
        rows = raw_rows()
        self.assertEqual(agents["interactive_rows_have_state"],
                         any("state" in r for r in rows if r.get("kind") == "interactive"))
        self.assertEqual(agents["background_rows_have_pid"],
                         any("pid" in r for r in rows if r.get("kind") == "background"))
        self.assertEqual(doc["claude"]["help"]["effort_levels"],
                         len(json.loads(text("self_report.json"))["claude"]["efforts"]))

    def test_attest_and_fixture_are_the_same_capture(self):
        """attest（server/cli_attest.json）とフィクスチャは同じ採取の回の値（capture_fixture.py --kind live が対で書く）:
        一覧の行数・版・登録簿・effort の列・models と ultra の無い数・interactive_minus_expected_rows（木の expected_rows と
        一覧の差）が、フィクスチャから数えた値と型ごと一致する＝片方だけ撮り直すと赤（2026-11-24 まで、フィクスチャは
        11-24 の採取・attest は 11-20 の採取〔interactive 21 行〕のままで、どの試験も気づかなかった）。"""
        doc = json.loads(SERVER_ATTEST.read_text(encoding="utf-8"))
        facts = fixture_facts(LIVE)
        self.assertEqual(typed({k: attest_at(doc, k) for k in facts}), typed(facts))

    def test_attest_rejects_null_and_free_text(self):
        self.assertEqual(probe_cli.attest_problems({"a": {"b": None}}), ["/a/b"])
        self.assertEqual(probe_cli.attest_problems({"version": "x y"}), ["/version"])
        self.assertEqual(probe_cli.attest_problems({"n": [1]}), ["/n"])
        self.assertEqual(probe_cli.attest_problems({"version": "1.2.3", "ok": True, "n": 3}), [])


class ProbeSummaryOnFixtureTest(unittest.TestCase):
    """probe_cli の数え方（summarize）を、実物の CLI の代わりにフィクスチャで通す。"""

    def test_summary_of_fixture_is_rc0(self):
        res = probe_cli.Res
        cases = json.loads(text("lsof_marks.json"))
        u9 = {"dir": "/fixture/x", "real": "/fixture/codex/thread-writer-locks",
              "marks": {k: "/fixture/x/" + os.path.basename(v) for k, v in cases["marks"].items()},
              "cases": [dict(c, stderr="e\n" * c["stderr_lines"]) for c in cases["cases"]], "holder": cases["holder"]}
        registry = {e["pid"]: json.dumps(e).encode("utf-8") for e in json.loads(text("registry.json"))}
        report = json.loads(text("self_report.json"))
        cap = {"claude_found": True, "claude_version": report["claude"]["version"],
               "help": {"efforts": report["claude"]["efforts"], "permission_modes": ["plan"]},
               "agents": res(0, text("agents.json").encode("utf-8"), b"", "", 0.1), "agents_sec": 0.1,
               "ps": res(0, text("ps.txt").encode("utf-8"), b"", "", 0.1),
               "comm": res(0, text("ps_comm.txt").encode("utf-8"), b"", "", 0.1),
               "registry": registry, "consistent": True, "attempts": 1, "lstart_localized": True, "u9": u9,
               "lsof_version": "4.91", "codex_locks": {"locks": 0, "holders": 0},
               "codex": {"found": True, "version": report["codex"]["version"],
                         "models": [{"slug": m["id"], "efforts": m["efforts"]} for m in report["codex"]["models"]]},
               "config": {".claude/settings.json": "unchanged"}}
        summary = probe_cli.summarize(cap)
        self.assertEqual(summary["verdict"], {"rc": 0, "reasons": []})
        self.assertEqual(summary["ps"]["diff"], 0)
        self.assertEqual(summary["registry"]["proc_start_equals_lstart"], summary["registry"]["json"])
        self.assertTrue(summary["u9"]["go"])
        dumped = json.dumps(summary, ensure_ascii=False)
        self.assertNotRegex(dumped, r"/fixture/\d|s-\d+\"|0000-4000-8000")   # 要約に cwd・名前・sid を出さない
        cap["config"] = {".claude/settings.json": "changed_during_calls"}
        self.assertEqual(probe_cli.summarize(cap)["verdict"]["rc"], 3)
        # ほかの会話も常に書く状態のファイルの変化は、止める理由にしない（知らせるだけ）
        cap["config"] = {".claude/settings.json": "unchanged", ".claude.json": "changed_shared"}
        self.assertEqual(probe_cli.summarize(cap)["verdict"]["rc"], 0)
        cap["config"] = {".claude/settings.json": "unchanged"}
        cap["agents"] = res(0, b"[]", b"", "", 0.1)
        self.assertEqual(probe_cli.summarize(cap)["verdict"]["rc"], 1)        # 木に会話が居るのに一覧が 0 件


class CaptureAttestPairTest(unittest.TestCase):
    """採取（probe_cli.py --capture）→ 切り出し（capture_fixture.py --kind live）の対を合成の採取で通す（実物の CLI は起こさない＝
    collect の代わりに合成の世界を渡す）。生の値に見立てた字（zz-pair-…・ホーム・ユーザー名・ホスト名）は出力に残らない。"""

    HOME = "/Users/zzpairuser"
    NOW = 1763600000.0
    DROPPED = "31.41.59"            # 捨てる引数の値（版の形＝attest に置けてしまう字・漏れの門が attest も数えるかを見る）

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="attest-pair-"))    # リポジトリの外（write_capture はリポジトリの中を断る）
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src, self.out = self.tmp / "raw", self.tmp / "out"
        self.cap = self.world()

    def world(self):
        """collect() が返す形の合成の世界（verdict が rc 0 になる形・U9 の 6 通り）。捨てる引数の 1 つは採取の日と同じ字
        （2026-11-24 の実物の採取と同じ＝attest の日付を漏れと数えずに書けること）。"""
        home, ms = self.HOME, int(self.NOW * 1000)
        day = datetime.date.fromtimestamp(self.NOW).isoformat()

        def sid(n):
            return "cccccccc-3333-4333-8333-%012d" % n
        lstart = "Wed Nov 19 01:00:00 2025"
        agents = [{"id": sid(3)[:8], "cwd": home + "/zz-pair-proj", "kind": "background", "startedAt": ms - 9000000,
                   "sessionId": sid(3), "name": "zz-pair-old", "state": "blocked"},
                  {"pid": 6001, "cwd": home + "/zz-pair-proj", "kind": "interactive", "startedAt": ms - 60000,
                   "sessionId": sid(1), "name": "zz-pair-one", "status": "idle"},
                  {"pid": 6101, "cwd": home + "/zz-pair-proj", "kind": "interactive", "startedAt": ms - 50000,
                   "sessionId": sid(2), "name": "zz-pair-two", "status": "waiting", "waitingFor": "permission prompt"}]
        ps = "\n".join(["    1     0 ??       %s     /sbin/launchd" % lstart,
                        " 4000     1 ??       %s     /opt/homebrew/bin/tmux -L zz-pair-tmux" % lstart,
                        " 6000  4000 ttys001  %s     /bin/zsh -l" % lstart,
                        " 6001  6000 ttys001  %s     %s/.local/bin/claude --model zz-pair-model --resume %s"
                        % (lstart, home, self.DROPPED),
                        " 6100  4000 ttys002  %s     /bin/zsh -l" % lstart,
                        " 6101  6100 ttys002  %s     %s/.local/bin/claude -n zz-pair-two --resume %s"
                        % (lstart, home, day)]) + "\n"
        comm = "\n".join([" 4000 /opt/homebrew/bi /opt/homebrew/bin/tmux -L zz-pair-tmux",
                          " 6001 %-16s %s/.local/bin/claude --model zz-pair-model" % ((home + "/.local")[:16], home)]) + "\n"
        registry = {pid: json.dumps({"pid": pid, "sessionId": s, "cwd": home + "/zz-pair-proj", "procStart": lstart,
                                     "kind": "interactive", "entrypoint": "cli", "version": "9.9.9"}).encode("utf-8")
                    for pid, s in ((6001, sid(1)), (6101, sid(2)))}
        tmpd = "/var/folders/zz/zzpairuser/T/aioffice-u9-z"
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
        return {"home": home, "user": "zzpairuser", "host": "zzpairhost.local", "capturedAt": self.NOW,
                "attested": day, "claude_found": True, "claude_version": "9.9.9",
                "help": {"efforts": ["low", "high"], "permission_modes": ["default", "plan"],
                         "flags": ["--model", "--resume", "-n"]},
                "agents": res(0, json.dumps(agents).encode("utf-8"), b"", "", 0.1), "agents_sec": 0.1,
                "ps": res(0, ps.encode("utf-8"), b"", "", 0.1), "comm": res(0, comm.encode("utf-8"), b"", "", 0.1),
                "registry": registry, "consistent": True, "attempts": 1, "lstart_localized": True,
                "u9": {"dir": tmpd, "real": real, "holder": 7100, "marks": marks, "cases": cases}, "lsof_version": "4.91",
                "codex": {"found": True, "version": "9.9.8",
                          "models": [{"slug": "zz-pair-model-a", "efforts": ["low", "ultra"]},
                                     {"slug": "zz-pair-model-b", "efforts": ["low"]}]},
                "codex_locks": {"locks": 0, "holders": 0}, "config": {".claude/settings.json": "unchanged"}}

    def probe(self, *argv, cap=None):
        """probe_cli.main を、collect の代わりに合成の世界で回す（出力は捨てる）→ 終了コード。"""
        with mock.patch.object(probe_cli, "collect", return_value=copy.deepcopy(cap or self.cap)), \
                contextlib.redirect_stdout(io.StringIO()):
            return probe_cli.main(list(argv))

    def attest(self):
        return json.loads((self.src / cf.LIVE_ATTEST).read_text(encoding="utf-8"))

    def put_attest(self, doc):
        (self.src / cf.LIVE_ATTEST).write_text(probe_cli.attest_text(doc), encoding="utf-8")

    def refused(self, pattern):
        """capture_live が pattern の理由で断り、フィクスチャも attest も書かない。"""
        with self.assertRaisesRegex(SystemExit, pattern):
            cf.capture_live(self.src, self.out)
        self.assertFalse(self.out.exists())

    def test_capture_writes_the_attest_only_on_rc0(self):
        """rc 0 の回は採取に attest.json（--write-attest と同じ中身・0600）／rc≠0 の回は書かない（ほかの採取は書く）。"""
        written = self.tmp / "written.json"
        self.assertEqual(self.probe("--capture", str(self.src), "--write-attest", str(written)), 0)
        path = self.src / cf.LIVE_ATTEST
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(path.read_bytes(), written.read_bytes())
        want = probe_cli.attest_of(probe_cli.summarize(self.cap), self.cap["attested"])
        self.assertEqual(self.attest(), want)
        self.assertEqual((want["claude"]["agents_json"]["interactive_rows"], want["attested"]), (2, self.cap["attested"]))
        broken = dict(self.cap, agents=probe_cli.Res(0, b"[]", b"", "", 0.1))     # 木に会話が居るのに一覧が 0 件＝rc 1
        other = self.tmp / "raw-rc1"
        self.assertEqual(self.probe("--capture", str(other), cap=broken), 1)
        self.assertTrue((other / "agents.json").is_file())
        self.assertFalse((other / cf.LIVE_ATTEST).exists())
        with self.assertRaisesRegex(SystemExit, "attest.json が無い"):             # その採取は切り出しが断る
            cf.capture_live(other, self.out)
        self.assertFalse(self.out.exists())

    def test_capture_fixture_writes_the_pair(self):
        """CLI（--out を別に指す）: フィクスチャ 6 ファイルと <out>/cli_attest.json を対で書き、server/cli_attest.json は変えない。
        書いた attest は採取の attest.json と同じ中身・フィクスチャから数えた値と一致する。"""
        self.assertEqual(self.probe("--capture", str(self.src)), 0)
        before = SERVER_ATTEST.read_bytes()

        def restore():                                      # 書き先の決まりが壊れた回でも、本物の attest を残さない
            if SERVER_ATTEST.read_bytes() != before:
                SERVER_ATTEST.write_bytes(before)
        self.addCleanup(restore)
        res = subprocess.run([sys.executable, str(ROOT / "tools" / "capture_fixture.py"), "--kind", "live", str(self.src),
                              "--out", str(self.out)], capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout[-400:] + res.stderr[-400:])
        self.assertEqual(SERVER_ATTEST.read_bytes(), before)                      # 試しの回で server を書き換えない
        names = {p.name for p in self.out.iterdir()}
        self.assertEqual(names, set(cf.LIVE_FILES) | {cf.LIVE_ATTEST_OUT})
        written = (self.out / cf.LIVE_ATTEST_OUT).read_text(encoding="utf-8")
        self.assertEqual(written, (self.src / cf.LIVE_ATTEST).read_text(encoding="utf-8"))
        doc = json.loads(written)
        facts = fixture_facts(self.out)
        self.assertEqual(typed({k: attest_at(doc, k) for k in facts}), typed(facts))
        everything = "\n".join(p.read_text(encoding="utf-8") for p in self.out.iterdir()).lower()
        for raw in (self.HOME, "zzpairuser", "zzpairhost", "zz-pair", self.DROPPED):
            self.assertNotIn(raw.lower(), everything)

    def test_attest_out_defaults(self):
        """書き先: 既定の --out（tests/fixtures/live）なら server/cli_attest.json・別の --out なら <out>/cli_attest.json・指定が勝つ。"""
        self.assertEqual(cf.live_attest_out(cf.LIVE_DIR), SERVER_ATTEST)
        self.assertEqual(cf.live_attest_out(ROOT / "tests" / "fixtures" / ".." / "fixtures" / "live"), SERVER_ATTEST)
        self.assertEqual(cf.live_attest_out(self.out), self.out / cf.LIVE_ATTEST_OUT)
        self.assertEqual(cf.live_attest_out(cf.LIVE_DIR, self.tmp / "x.json"), self.tmp / "x.json")

    def test_refuses_a_capture_without_the_attest(self):
        self.assertEqual(self.probe("--capture", str(self.src)), 0)
        (self.src / cf.LIVE_ATTEST).unlink()
        self.refused("attest.json が無い")
        (self.src / cf.LIVE_ATTEST).write_text("{broken", encoding="utf-8")
        self.refused("attest.json が読めない")

    def test_refuses_values_the_attest_cannot_hold(self):
        """null・版の形でない字は、採取から数え直せない鍵（比べない鍵）でも断る（probe_cli.attest_problems）。"""
        self.assertEqual(self.probe("--capture", str(self.src)), 0)
        good = self.attest()
        for path, value in (("lsof/version", None), ("ps/lstart_localized_without_c_locale", "yes"),
                            ("codex/tools_json_rows_without_ultra", [1])):
            with self.subTest(path=path):
                doc = copy.deepcopy(good)
                keys = path.split("/")
                doc[keys[0]][keys[1]] = value
                self.put_attest(doc)
                self.refused("置けない値がある.*/" + re.escape(path))

    def test_refuses_counts_that_differ_from_the_capture(self):
        """採取から数え直した値と 1 つでも違えば断る（数・版・日付・型・鍵の欠け・知らない鍵）。"""
        self.assertEqual(self.probe("--capture", str(self.src)), 0)
        good = self.attest()
        self.assertEqual(good["claude"]["agents_json"]["background_rows"], 1)

        def bump(value):
            return value + 1
        changes = (("行数", "claude/agents_json/interactive_rows", bump),
                   ("裏の行数", "claude/agents_json/background_rows", bump),
                   ("木との差", "claude/agents_json/interactive_minus_expected_rows", bump),
                   ("知らない種類", "claude/agents_json/unknown_kind_rows", bump),
                   ("登録簿", "claude/registry/json_per_interactive_row", lambda v: not v),
                   ("claude の版", "claude/version", lambda v: "9.9.7"), ("codex の版", "codex/version", lambda v: "9.9.7"),
                   ("effort の列", "claude/help/effort_levels", bump), ("models", "codex/models_in_cache", bump),
                   ("ultra の無い行", "codex/models_without_ultra", bump), ("引数の最長", "ps/args_longest_chars", bump),
                   ("印の lsof", "lsof/opened_mark_rc", bump), ("日付", "attested", lambda v: "2001-01-01"),
                   ("型（True と 1）", "claude/agents_json/background_rows", lambda v: True),
                   ("鍵の欠け", "claude/agents_json/interactive_rows", KeyError),
                   ("知らない鍵", "claude/agents_json/extra_rows", lambda v: 1))
        for label, path, change in changes:
            with self.subTest(label):
                doc = copy.deepcopy(good)
                *parents, leaf = path.split("/")
                node = doc
                for key in parents:
                    node = node[key]
                if change is KeyError:
                    del node[leaf]
                else:
                    node[leaf] = change(node.get(leaf))
                self.assertNotEqual(json.dumps(doc, sort_keys=True), json.dumps(good, sort_keys=True))
                self.put_attest(doc)
                self.refused("数が合わない.*/" + re.escape(path) + "（")

    def test_leak_gate_counts_the_attest_too(self):
        """attest に置けてしまう字（版の形）でも、元の値（捨てた引数）と同じなら漏れと数えて書かない。採取の日は数えない
        （attest が載せる公開の事実＝採取の日と一致を確かめてある）。"""
        self.assertEqual(self.probe("--capture", str(self.src)), 0)
        doc = self.attest()
        doc["lsof"]["version"] = self.DROPPED                 # 比べない鍵（採取に入らない事実）に、元の値と同じ字
        self.put_attest(doc)
        self.refused("元の値が 1 件残った")

    # ⑩ 生の採取の後始末（capture_fixture.py --kind live の入口＝main が、書き出しを全部済ませた後に消す）
    def raw(self, name="aioffice-probe-x"):
        """probe_cli.py --capture（合成の世界）で書いた生の採取の道筋（self.tmp の下＝リポジトリの外）。"""
        path = self.tmp / name
        self.assertEqual(self.probe("--capture", str(path)), 0)
        return path

    def cut(self, raw, *extra):
        """capture_fixture.py --kind live <raw> --out self.out（CLI の入口）→ 出力。断った回は SystemExit がそのまま出る。"""
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            cf.main(["--kind", "live", str(raw), "--out", str(self.out), *extra])
        return said.getvalue()

    @staticmethod
    def names(path):
        return sorted(str(p.relative_to(path)) for p in Path(path).rglob("*"))

    def assert_kept(self, raw, reason, *extra, look=None):
        """書き出しは済み（フィクスチャ 6 ファイルがある）・生の採取は 1 つも消さない・理由を 1 行。"""
        look = look or raw
        before = self.names(look)
        self.assertTrue(before)
        said = self.cut(raw, *extra)
        self.assertEqual(self.names(look), before)
        self.assertIn("生の採取は消さない（" + reason, said)
        self.assertLessEqual(set(cf.LIVE_FILES), {p.name for p in self.out.iterdir()})

    def test_raw_capture_is_removed_after_the_pair_is_written(self):
        """書き出しが全部済んだら、生の採取（probe_cli の書く物だけ・registry/ の下も）をその場で消す。隣の採取には触らない。"""
        raw = self.raw()
        self.assertLessEqual({p.name for p in raw.iterdir()},                  # probe_cli は後始末が知っている物だけを書く
                             set(probe_cli.CAPTURE_FILES) | {probe_cli.CAPTURE_REGISTRY})
        self.assertTrue((raw / probe_cli.CAPTURE_REGISTRY / "6001.json").is_file())
        other = self.tmp / "aioffice-probe-other"
        other.mkdir()
        (other / "agents.json").write_text("[]", encoding="utf-8")
        said = self.cut(raw)
        self.assertFalse(raw.exists())
        self.assertIn("生の採取を消した", said)
        self.assertEqual({p.name for p in self.out.iterdir()}, set(cf.LIVE_FILES) | {cf.LIVE_ATTEST_OUT})
        self.assertTrue((other / "agents.json").is_file())

    def test_keep_raw_keeps_the_capture(self):
        raw = self.raw()
        before = self.names(raw)
        said = self.cut(raw, "--keep-raw")
        self.assertEqual(self.names(raw), before)
        self.assertIn("--keep-raw", said)
        self.assertEqual({p.name for p in self.out.iterdir()}, set(cf.LIVE_FILES) | {cf.LIVE_ATTEST_OUT})

    def test_refused_capture_keeps_the_raw(self):
        """断った回は消さない（規則を直して同じ採取で撮り直す）。"""
        raw = self.raw()
        doc = json.loads((raw / cf.LIVE_ATTEST).read_text(encoding="utf-8"))
        doc["claude"]["agents_json"]["interactive_rows"] += 1
        (raw / cf.LIVE_ATTEST).write_text(probe_cli.attest_text(doc), encoding="utf-8")
        before = self.names(raw)
        with self.assertRaisesRegex(SystemExit, "数が合わない"):
            self.cut(raw)
        self.assertEqual(self.names(raw), before)
        self.assertFalse(self.out.exists())

    def test_raw_kept_when_the_name_is_not_a_probe_capture(self):
        self.assert_kept(self.raw("probe-raw"), "採取先の名前が %s で始まらない" % probe_cli.CAPTURE_PREFIX)

    def test_raw_kept_inside_the_repo(self):
        base = ROOT / "tests" / "artifacts" / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        holder = Path(tempfile.mkdtemp(prefix="raw-in-repo-", dir=base))
        self.addCleanup(shutil.rmtree, holder, True)
        inside = holder / "aioffice-probe-x"
        shutil.copytree(self.raw(), inside)               # probe_cli はリポジトリの中へ書かない＝外で書いて写す
        self.assert_kept(inside, "採取先がリポジトリの中")

    def test_raw_kept_with_things_probe_does_not_write(self):
        for i, rel in enumerate(("notes.txt", "registry/notes.txt", "extra/x.json")):
            with self.subTest(rel=rel):
                raw = self.raw("aioffice-probe-u%d" % i)
                (raw / rel).parent.mkdir(exist_ok=True)
                (raw / rel).write_text("x", encoding="utf-8")
                self.assert_kept(raw, "採取先に probe_cli の書かない物がある（1 件）")

    def test_raw_kept_with_symlinks_inside(self):
        for i, rel in enumerate(("ps_comm.txt", "registry/6001.json")):
            with self.subTest(rel=rel):
                raw = self.raw("aioffice-probe-l%d" % i)
                real = self.tmp / ("linked-%d" % i)
                (raw / rel).rename(real)
                (raw / rel).symlink_to(real)                  # 切り出しはリンクの先を読める＝書き出しは済む
                self.assert_kept(raw, "採取先にシンボリックリンクがある（1 件）")
                self.assertTrue(real.is_file())

    def test_raw_kept_when_the_capture_path_is_a_symlink(self):
        raw = self.raw()
        link = self.tmp / "aioffice-probe-link"
        link.symlink_to(raw, target_is_directory=True)
        self.assert_kept(link, "採取先がシンボリックリンク", look=raw)
        self.assertTrue(link.is_symlink())

    def test_raw_kept_when_an_output_is_inside_it(self):
        """書き出し先（ここでは attest）が採取の中なら消さない（消すと書いた物まで消える）。"""
        raw = self.raw()
        self.assert_kept(raw, "書き出し先が採取の中", "--attest-out", str(raw / cf.LIVE_ATTEST))
        self.assertTrue((raw / cf.LIVE_ATTEST).is_file())


class ConfigGuardTest(unittest.TestCase):
    """既定の設定の見張り: 止めるのは設定そのもの（settings.json・config.toml）の変化だけ。"""

    def test_shared_state_file_never_stops_the_probe_but_strict_configs_do(self):
        with tempfile.TemporaryDirectory(prefix="probe_guard_") as tmp:
            home = Path(tmp)
            (home / ".claude").mkdir()
            (home / ".codex").mkdir()
            for name in probe_cli.CONFIGS:
                (home / name).write_text("a", encoding="utf-8")
            guard = probe_cli.ConfigGuard(home)
            # 自分の呼び出しの間に、ほかの会話が状態のファイルを書いた
            guard.call(lambda: (home / ".claude.json").write_text("b" * 2, encoding="utf-8"))
            self.assertEqual(guard.result(), {".claude/settings.json": "unchanged", ".claude.json": "changed_shared",
                                              ".codex/config.toml": "unchanged"})
            guard.call(lambda: (home / ".claude" / "settings.json").write_text("c" * 3, encoding="utf-8"))
            self.assertEqual(guard.result()[".claude/settings.json"], "changed_during_calls")
            (home / ".codex" / "config.toml").write_text("d" * 4, encoding="utf-8")
            self.assertEqual(guard.result()[".codex/config.toml"], "changed")


if __name__ == "__main__":
    unittest.main()
