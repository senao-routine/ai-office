# -*- coding: utf-8 -*-
"""R142-S3a: 置き場の地図（server/office_hosts.py・正本= docs/hosts.md）。会話と tmux の pane を pid の親子だけで結ぶ。

  ① 合成の ps と list-panes で解決できる: 自分の窓 12 本の形・実物の形（部屋の子＝room・エディタ直＝gui）・pid 欠け＝other・
     pane の番号が 2 つのソケットで衝突しても取り違えない・共有の pane と終わった pane は結ばない・登録簿で pid の使い回しを見る
  ② 会話の鍵 tmux:<ソケット>:<サーバーの pid>:<起動時刻>:<pane>・サーバーの立て直しで同じ %N が別の鍵・own（型 A）・
     in_ledger・unlisted（台帳にあり pane も在るのに一覧の行が無い会話＝by_sid に出ない）
  ③ 台帳（読むだけ）: 無い・空・壊れている・形が違う・リンク・FIFO・大きすぎる → 空で落ちない
  ④ 照会の失敗は ok が偽・最後の値を stale で（300 秒まで）・max_age は使い回す・newer_than は引き直す
  ⑤ GET /api/hosts（loopback＋X-Office-Local・各会話に own と in_ledger）・office_json に載らない・呼ばれるまで照会 0
  ⑥ office_hosts.py は読むだけ（書く・作る・裏のスレッドの口が無い）
  ⑦ 本物の tmux（一時フォルダの使い捨てのソケットだけ）で形と鍵と修飾つきの select-window を確かめる
本人の tmux には触れない（ソケットは一時フォルダの中だけ・偽の tmux は命令を記録するだけ）。一時 HOME で回す。
"""
import ast
import errno
import http.client
import importlib.util
import io
import json
import os
import re
import select
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
LIVE = ROOT / "tests" / "fixtures" / "live"
SRC = ROOT / "server" / "office_hosts.py"
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))
import _live_recorded as recorded  # noqa: E402
import office_hosts as oh  # noqa: E402
import office_proc  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402
from tmux_fixture import (Counted, Disposable, FakeTmuxWorld, client, live_of, pane, ps_line,  # noqa: E402,F401
                          sid)

START = 1700000000
KEY = re.compile(r"\Atmux:[A-Za-z0-9._-]+:[0-9]+:[0-9]+:%[0-9]+\Z")


def twelve_windows():
    """本人の窓の形（-L claude・セッション main・窓 13 枚・各 1 pane・12 枚が claude・1 枚はホームの zsh と python）。"""
    lines = [ps_line(1, 0, "??", "/sbin/launchd"),
             ps_line(900, 1, "??", "/opt/homebrew/bin/tmux -L claude -f /fixture/conf new-session -d -s main")]
    panes, pairs = [], []
    for i in range(13):
        zsh = 1000 + 10 * i
        tty = "ttys%03d" % (10 + i)
        lines.append(ps_line(zsh, 900, tty, "/bin/zsh"))
        panes.append(pane(900, START, "%%%d" % (3 * i), zsh, "@%d" % (3 * i)))
        if i == 0:
            lines.append(ps_line(zsh + 1, zsh, tty, "/usr/bin/python3 /fixture/home.py"))
        else:
            lines.append(ps_line(zsh + 1, zsh, tty, "/fixture/bin/claude -n --remote-control"))
            pairs.append((zsh + 1, sid(i)))
    return "\n".join(lines), panes, pairs


def two_sockets_tree():
    """2 つのソケット（本人の claude・型 A の aioffice）とエディタ直の会話。"""
    return "\n".join([
        ps_line(1, 0, "??", "/sbin/launchd"),
        ps_line(900, 1, "??", "/opt/homebrew/bin/tmux -L claude new-session -d -s main"),
        ps_line(1000, 900, "ttys010", "/bin/zsh"),
        ps_line(1001, 1000, "ttys010", "claude"),
        ps_line(1010, 900, "ttys011", "/bin/zsh"),
        ps_line(1011, 1010, "ttys011", "claude"),
        ps_line(700, 1, "??", "/opt/homebrew/bin/tmux -S /fixture/aioffice new-session -d -s aio-1"),
        ps_line(710, 700, "ttys020", "/fixture/bin/claude --session-id"),
        ps_line(800, 1, "??", "/Applications/Some Editor.app/Contents/MacOS/Some Editor"),
        ps_line(801, 800, "ttys030", "/usr/bin/login"),
        ps_line(802, 801, "ttys030", "-zsh"),
        ps_line(803, 802, "ttys030", "claude"),
    ])


class _Case(unittest.TestCase):
    def world(self, tree_text="", pairs=(), sockets=("claude",), **kw):
        state = {"tree": sp.parse_ps(tree_text), "live": live_of(pairs)}
        w = FakeTmuxWorld(self, sockets=sockets,
                          live=lambda max_age=None, newer_than=None: state["live"],
                          tree=lambda: state["tree"], **kw)
        w.state = state
        return w


class MapShapeTest(_Case):
    """① ② 合成の ps と list-panes で解決できる。"""

    def test_twelve_own_windows(self):
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        h = oh.snapshot()
        self.assertTrue(h.ok)
        self.assertEqual(set(h.by_sid), {s for _pid, s in pairs})
        self.assertEqual((h.unlisted, h.stale), ({}, frozenset()))
        keys = set()
        for i in range(1, 13):
            row = h.by_sid[sid(i)]
            self.assertEqual(row.kind, "tmux")
            self.assertEqual(row.key, "tmux:claude:900:%d:%%%d" % (START, 3 * i))
            self.assertEqual((row.sock, row.own, row.in_ledger, row.win, row.pane, row.size),
                             ("claude", False, False, "@%d" % (3 * i), "%%%d" % (3 * i), (140, 37)))
            keys.add(row.key)
        self.assertEqual(len(keys), 12)
        self.assertEqual(w.commands(), ["list-panes"])                  # ソケット 1 本に 1 回だけ

    def test_real_shapes_room_and_gui(self):
        """実物の形（匿名化済みの ps・一覧・登録簿）: 自分の窓は tmux で鍵つき・部屋の子は room で画面なし・
        デスクトップアプリの中の会話は gui。部屋の子は今の採取（2026-11-24）に居ない＝前の採取に記録された形を部屋の本体の
        下へ足す（木の行・一覧の行・tmux の項が本体の pane の登録簿の項＝tests/_live_recorded.py）。"""
        text = (LIVE / "ps.txt").read_text(encoding="utf-8")
        rows = json.loads((LIVE / "agents.json").read_text(encoding="utf-8"))
        registry = json.loads((LIVE / "registry.json").read_text(encoding="utf-8"))
        lines, pairs = recorded.room_children(sp.parse_ps(text))
        self.assertTrue(pairs)
        tree = sp.parse_ps(text + "\n" + "\n".join(lines))
        for i, (pid, _body) in enumerate(pairs if lines else (), 1):   # 実物の部屋の子が居る採取は一覧と登録簿にも実物の行がある
            rows.append({"kind": "interactive", "pid": pid, "sessionId": sid(900 + i), "startedAt": 978000000000,
                         "status": "idle", "cwd": "/fixture/1", "name": "s-1"})
            registry.append({"pid": pid, "sessionId": sid(900 + i), "procStart": tree[pid].lstart, "kind": "interactive",
                             "entrypoint": recorded.ROOM_CHILD_ENTRYPOINT, "tmux": "t-9:@%d.%%%d" % (i, i)})
        live = scb.parse_live(json.dumps(rows))
        state = {"tree": tree, "live": live}
        w = FakeTmuxWorld(self, sockets=("claude", "default"),
                          live=lambda max_age=None, newer_than=None: state["live"], tree=lambda: state["tree"])
        sessions = w.home / ".claude" / "sessions"
        sessions.mkdir()
        for entry in registry:
            (sessions / ("%d.json" % entry["pid"])).write_text(json.dumps(entry), encoding="utf-8")
        own, rooms, want = [], {}, {}
        for entry in registry:
            if not entry.get("tmux"):
                continue
            sess, rest = entry["tmux"].split(":", 1)
            win, pane_id = rest.split(".")
            if entry["entrypoint"] == "cli":
                zsh = tree[entry["pid"]].ppid
                own.append(pane(tree[zsh].ppid, START, pane_id, zsh, win, session=sess))
                want[entry["sessionId"]] = (win, pane_id)
            else:
                body = tree[entry["pid"]].ppid                         # 部屋の本体（remote-control）→ その親の bash が pane
                rooms[tree[body].ppid] = pane(tree[tree[body].ppid].ppid, START + 1, pane_id, tree[body].ppid, win,
                                              size="80x24", attached=0, session=sess)
        w.set("claude", panes=own)
        w.set("default", panes=sorted(set(rooms.values())))
        h = oh.snapshot()
        self.assertTrue(h.ok, oh.hosts_json()["why"])
        kinds = {}
        for row in live.rows:
            got = h.by_sid[row.sid]
            kinds.setdefault(got.kind, set()).add(row.sid)
            if row.sid in want:
                self.assertEqual(got.kind, "tmux")
                self.assertEqual((got.win, got.pane), want[row.sid])  # 登録簿の tmux の項と同じ窓（項は使っていない）
                self.assertRegex(got.key, KEY)
                self.assertEqual(got.sock, "claude")
            else:
                self.assertIsNone(got.key)
                self.assertIn(got.kind, ("room", "gui"))
        self.assertEqual(set(kinds), {"tmux", "room", "gui"})
        self.assertEqual(len(kinds["tmux"]), len(want))
        for s in kinds["room"]:
            self.assertEqual(oh.hosts_json()["hosts"][s]["reason"], "room")   # 部屋の子は画面なし（部屋の pane に結ばない）
        self.assertEqual(len(h.by_sid), len(live.rows))

    def test_zed_direct_is_gui_and_missing_pid_is_other(self):
        w = self.world(two_sockets_tree(), [(803, sid(1)), (4242, sid(2))])
        w.set("claude", panes=[pane(900, START, "%1", 1000, "@1")])
        h = oh.snapshot()
        self.assertEqual(h.by_sid[sid(1)], oh.HostRow("gui", None, None, False, False, None, None, None))
        self.assertEqual(h.by_sid[sid(2)], oh.HostRow("other", None, None, False, False, None, None, None))
        j = oh.hosts_json()["hosts"]
        self.assertEqual((j[sid(1)]["reason"], j[sid(2)]["reason"]), ("not_tmux", "no_proc"))

    def test_pane_ids_collide_across_sockets(self):
        """%0 が 2 つのソケットにあっても、pid の親子で正しいソケットに結ぶ（鍵はソケットの名前とサーバーで分かれる）。"""
        text = "\n".join([
            ps_line(900, 1, "??", "/opt/homebrew/bin/tmux -L claude"),
            ps_line(1000, 900, "ttys010", "/bin/zsh"), ps_line(1001, 1000, "ttys010", "claude"),
            ps_line(950, 1, "??", "/opt/homebrew/bin/tmux"),
            ps_line(2000, 950, "ttys011", "/bin/zsh"), ps_line(2001, 2000, "ttys011", "claude")])
        w = self.world(text, [(1001, sid(1)), (2001, sid(2))], sockets=("claude", "default"))
        w.set("claude", panes=[pane(900, START, "%0", 1000, "@0")])
        w.set("default", panes=[pane(950, START + 500, "%0", 2000, "@0", session="rc-x")])
        h = oh.snapshot()
        self.assertEqual(h.by_sid[sid(1)].key, "tmux:claude:900:%d:%%0" % START)
        self.assertEqual(h.by_sid[sid(2)].key, "tmux:default:950:%d:%%0" % (START + 500))
        self.assertEqual((h.by_sid[sid(1)].sock, h.by_sid[sid(2)].sock), ("claude", "default"))

    def test_shared_dead_and_ambiguous_panes_are_not_keys(self):
        text = "\n".join([
            ps_line(900, 1, "??", "/opt/homebrew/bin/tmux"),
            ps_line(1000, 900, "ttys010", "/bin/zsh"),
            ps_line(1001, 1000, "ttys010", "claude"), ps_line(1002, 1000, "ttys010", "claude"),   # 1 つの pane に 2 本
            ps_line(1100, 900, "ttys011", "/bin/zsh"), ps_line(1101, 1100, "ttys011", "claude"),  # 終わった pane の pid
            ps_line(1200, 900, "ttys012", "/bin/zsh"), ps_line(1201, 1200, "ttys012", "claude"),  # 2 つのソケットに同じ pid
            ps_line(1300, 900, "ttys013", "/bin/zsh"), ps_line(1301, 1300, "ttys013", "claude")])  # 窓に pane が 2 枚
        w = self.world(text, [(1001, sid(1)), (1002, sid(2)), (1101, sid(3)), (1201, sid(4)), (1301, sid(5))],
                       sockets=("claude", "other"))
        w.set("claude", panes=[pane(900, START, "%0", 1000, "@0"), pane(900, START, "%1", 1100, "@1", dead=1),
                               pane(900, START, "%2", 1200, "@2"), pane(900, START, "%3", 1300, "@3", panes=2)])
        w.set("other", panes=[pane(901, START, "%9", 1200, "@9")])
        h, j = oh.snapshot(), oh.hosts_json()["hosts"]
        for s in (sid(1), sid(2)):
            self.assertIsNone(h.by_sid[s].key)
            self.assertEqual((h.by_sid[s].win, j[s]["reason"]), ("@0", "shared"))
        self.assertEqual((h.by_sid[sid(3)].key, j[sid(3)]["reason"]), (None, "no_pane"))
        self.assertEqual((h.by_sid[sid(4)].key, j[sid(4)]["reason"]), (None, "shared"))
        self.assertEqual((h.by_sid[sid(5)].key, j[sid(5)]["reason"]), ("tmux:claude:900:%d:%%3" % START, "panes"))

    def test_same_pane_in_two_sessions_prefers_the_watched_one(self):
        text = "\n".join([ps_line(900, 1, "??", "tmux"), ps_line(1000, 900, "ttys010", "/bin/zsh"),
                          ps_line(1001, 1000, "ttys010", "claude")])
        self.world(text, [(1001, sid(1))]).set("claude", panes=[
            pane(900, START, "%4", 1000, "@4", attached=0, session="aaa"),
            pane(900, START, "%4", 1000, "@4", attached=1, session="main")])
        snap = oh._get(None, None)
        self.assertEqual(snap.details[sid(1)].session, "main")
        self.assertEqual(snap.hosts.by_sid[sid(1)].key, "tmux:claude:900:%d:%%4" % START)

    def test_pid_reuse_is_seen_through_the_registry(self):
        text = "\n".join([ps_line(900, 1, "??", "tmux"), ps_line(1000, 900, "ttys010", "/bin/zsh"),
                          ps_line(1001, 1000, "ttys010", "claude")])
        w = self.world(text, [(1001, sid(1))])
        w.set("claude", panes=[pane(900, START, "%4", 1000, "@4")])
        sessions = w.home / ".claude" / "sessions"
        sessions.mkdir()
        (sessions / "1001.json").write_text(json.dumps({"sessionId": sid(1), "procStart": "Mon Jan  1 00:00:00 2001"}),
                                            encoding="utf-8")
        self.assertEqual(oh.snapshot().by_sid[sid(1)].key, None)
        self.assertEqual(oh.hosts_json()["hosts"][sid(1)]["reason"], "reused")
        (sessions / "1001.json").write_text(json.dumps({"sessionId": sid(1), "procStart": "Fri Dec 29 22:31:58 2000"}),
                                            encoding="utf-8")
        self.assertRegex(oh.snapshot().by_sid[sid(1)].key, KEY)

    def test_registry_with_another_session_id_gives_no_key(self):
        """差し戻し 2-2: 登録簿の sid が一覧の sid と食い違う（/clear の途中）＝鍵を付けない・その回は確かめられない（stale）。"""
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        sessions = w.home / ".claude" / "sessions"
        sessions.mkdir()
        (sessions / "1011.json").write_text(json.dumps({"sessionId": sid(99), "procStart": "Fri Dec 29 22:31:58 2000"}),
                                            encoding="utf-8")
        (sessions / "1021.json").write_text(json.dumps({"sessionId": sid(2), "procStart": "Fri Dec 29 22:31:58 2000"}),
                                            encoding="utf-8")
        h = oh.snapshot()
        self.assertIsNone(h.by_sid[sid(1)].key)
        self.assertIn(sid(1), h.stale)
        self.assertEqual(oh.hosts_json(max_age=10)["hosts"][sid(1)]["reason"], "switching")
        self.assertRegex(h.by_sid[sid(2)].key, KEY)                    # 登録簿と一覧が合う会話は今までどおり
        self.assertNotIn(sid(2), h.stale)

    def test_a_dup_conversation_still_shares_the_pane(self):
        """差し戻し 2-3: pane を使う会話を、鍵を出せるかと分けて数える（片方が dup でも 2 本なら共有＝鍵なし）。"""
        text, panes, pairs = twelve_windows()
        extra = "\n".join([text, ps_line(1012, 1010, "ttys011", "claude"), ps_line(4000, 1, "ttys090", "claude")])
        w = self.world(extra, pairs + [(1012, sid(50)), (4000, sid(50))])
        w.set("claude", panes=panes)
        h = oh.snapshot()
        self.assertIsNone(h.by_sid[sid(1)].key)
        self.assertEqual(oh.hosts_json(max_age=10)["hosts"][sid(1)]["reason"], "shared")
        self.assertRegex(h.by_sid[sid(2)].key, KEY)

    def test_a_pane_hidden_behind_a_zoomed_pane(self):
        """差し戻し 2-4: ほかの pane が拡大表示中で見えない pane は理由 hidden（鍵は付く・［ターミナルを前へ］は断る）。"""
        text, panes, pairs = twelve_windows()
        panes = [line for line in panes if "\t%3\t" not in line]
        panes += [pane(900, START, "%3", 1010, "@3", panes=2, zoomed=1, active=0),
                  pane(900, START, "%99", 7777, "@3", panes=2, zoomed=1, active=1)]
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        h = oh.snapshot()
        self.assertEqual(h.by_sid[sid(1)].key, "tmux:claude:900:%d:%%3" % START)
        self.assertEqual(oh.hosts_json(max_age=10)["hosts"][sid(1)]["reason"], "hidden")
        self.assertEqual(oh.hosts_json(max_age=10)["hosts"][sid(2)]["reason"], "")

    def test_time_cwd_and_name_do_not_bind(self):
        """識別の掟 I1: 一覧の cwd・名前・時刻と ps の時刻を変えても、結び先は変わらない（pid の親子だけ）。"""
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        before = oh.snapshot().by_sid
        w.state["live"] = live_of(pairs, cwd="/elsewhere", name="other", startedAt=1)
        w.state["tree"] = sp.parse_ps(text.replace("Fri Dec 29 22:31:58 2000", "Mon Jan  1 00:00:00 2001"))
        self.assertEqual(oh.snapshot().by_sid, before)


class KeyAndLedgerTest(_Case):
    """② 鍵・own・in_ledger・unlisted・サーバーの立て直し。③ 台帳は読むだけ・壊れても落ちない。"""

    def setUp(self):
        self.w = self.world(two_sockets_tree(), [(1001, sid(1)), (710, sid(3))], sockets=("claude", "aioffice"))
        self.w.set("claude", panes=[pane(900, START, "%0", 1000, "@0"), pane(900, START, "%1", 1010, "@1")])
        self.w.set("aioffice", panes=[pane(700, START + 100, "%0", 700 + 10, "@0", attached=0, session="aio-1")])
        self.k_own = "tmux:aioffice:700:%d:%%0" % (START + 100)

    def test_key_shape_own_and_in_ledger(self):
        h = oh.snapshot()
        mine, app = h.by_sid[sid(1)], h.by_sid[sid(3)]
        self.assertRegex(mine.key, KEY)
        self.assertEqual((mine.own, mine.in_ledger), (False, False))
        self.assertEqual((app.key, app.own, app.in_ledger), (self.k_own, True, False))
        self.w.write_ledger({self.k_own: {"sid": sid(3), "project": "0123456789ab", "model": "m", "effort": "high",
                                          "flags": ["--remote-control"], "at": 1.0}})
        oh._reset()
        self.assertTrue(oh.snapshot().by_sid[sid(3)].in_ledger)

    def test_unlisted_is_not_in_by_sid(self):
        """台帳にあり pane も在るのに一覧の行がまだ無い会話は unlisted（sid は台帳の sessionId）・by_sid に出ない。"""
        k2 = "tmux:claude:900:%d:%%1" % START                          # 一覧の行が無い pane（1010 の下の claude は一覧に無い）
        self.w.write_ledger({self.k_own: {"sid": sid(3)}, k2: {"sid": sid(7), "place": "borrow"}})
        h = oh.snapshot()
        self.assertEqual(h.unlisted, {sid(7): k2})
        self.assertNotIn(sid(7), h.by_sid)
        self.assertFalse(set(h.unlisted) & set(h.by_sid))
        self.assertEqual(oh.hosts_json()["unlisted"], {sid(7): k2})
        # 一覧に行が出たら unlisted から外れ、その pane の会話として by_sid に出る（間借りの窓は own が偽）
        self.w.state["live"] = live_of([(1001, sid(1)), (710, sid(3)), (1011, sid(8))])
        oh._reset()
        h = oh.snapshot()
        self.assertEqual(h.unlisted, {})
        self.assertEqual((h.by_sid[sid(8)].key, h.by_sid[sid(8)].own, h.by_sid[sid(8)].in_ledger), (k2, False, True))
        # 台帳の sessionId の会話が別の行で一覧にある（/clear の後の古い sid など）＝unlisted に入れない
        self.w.write_ledger({k2: {"sid": sid(1)}})
        oh._reset()
        self.w.state["live"] = live_of([(1001, sid(1))])
        self.assertEqual(oh.snapshot().unlisted, {})

    def test_server_restart_changes_the_key(self):
        """専用サーバーが落ちて立て直されると、同じ %0 でも別の鍵（台帳の古い鍵は in_ledger にも unlisted にもならない）。"""
        self.w.write_ledger({self.k_own: {"sid": sid(3)}})
        first = oh.snapshot().by_sid[sid(3)]
        self.assertEqual((first.key, first.in_ledger), (self.k_own, True))
        self.w.state["tree"] = sp.parse_ps(two_sockets_tree().replace(" 700     1", " 701     1")
                                           .replace("  710   700", "  710   701"))
        self.w.set("aioffice", panes=[pane(701, START + 900, "%0", 710, "@0", attached=0, session="aio-1")])
        self.w.state["live"] = live_of([(1001, sid(1)), (710, sid(4))])
        oh._reset()
        h = oh.snapshot()
        again = h.by_sid[sid(4)]
        self.assertEqual(again.pane, "%0")
        self.assertNotEqual(again.key, self.k_own)
        self.assertEqual(again.key, "tmux:aioffice:701:%d:%%0" % (START + 900))
        self.assertFalse(again.in_ledger)
        self.assertEqual(h.unlisted, {})

    def test_ledger_missing_empty_or_broken_does_not_fail(self):
        ok_key = self.k_own
        cases = {"無い": None, "空": "", "JSON でない": "{", "配列": "[]", "版が違う": '{"v": 9, "windows": {}}',
                 "windows が配列": '{"v": 1, "windows": []}', "鍵の形が違う": '{"v": 1, "windows": {"x": {"sid": "a"}}}',
                 "行が文字列": '{"v": 1, "windows": {"%s": "x"}}' % ok_key, "壊れた UTF-8": b'{"v": 1, "\xff": 1}',
                 "深い入れ子": "[" * 100000}
        for why, raw in cases.items():
            with self.subTest(why):
                path = self.w.home / ".claude" / "office_hosts" / "ledger.json"
                if raw is None:
                    if path.exists():
                        path.unlink()
                elif isinstance(raw, bytes):
                    self.w.write_ledger(raw="")
                    path.write_bytes(raw)
                else:
                    self.w.write_ledger(raw=raw)
                oh._reset()
                self.assertIsNone(oh.ledger_get(ok_key))
                self.assertEqual(oh.ledger_keys(), frozenset())
                h = oh.snapshot()
                self.assertTrue(h.ok)
                self.assertFalse(h.by_sid[sid(3)].in_ledger)

    def test_ledger_is_read_without_following_links_or_fifos(self):
        folder = self.w.home / ".claude" / "office_hosts"
        folder.mkdir(mode=0o700)
        real = self.w.base / "real.json"
        real.write_text(json.dumps({"v": 1, "windows": {self.k_own: {"sid": sid(3)}}}), encoding="utf-8")
        (folder / "ledger.json").symlink_to(real)
        self.assertEqual(oh.ledger_keys(), frozenset())               # リンクは辿らない
        (folder / "ledger.json").unlink()
        os.mkfifo(str(folder / "ledger.json"))
        t0 = time.monotonic()
        self.assertEqual(oh.ledger_keys(), frozenset())               # 読み手のいない FIFO で止まらない
        self.assertLess(time.monotonic() - t0, 2.0)
        (folder / "ledger.json").unlink()
        (folder / "ledger.json").write_text(" " * (oh.LEDGER_MAX + 1), encoding="utf-8")
        self.assertEqual(oh.ledger_keys(), frozenset())               # 大きすぎる

    def test_ledger_get_copies_only_the_known_fields(self):
        self.w.write_ledger({self.k_own: {"sid": sid(3), "place": "app", "project": "0123456789ab", "model": "m-1",
                                          "effort": "high", "flags": ["--remote-control", "-n", 5], "at": 12.5,
                                          "cwd": "/private/path", "env": {"K": "V"}, "text": "body"}})
        got = oh.ledger_get(self.k_own)
        self.assertEqual(got, {"sid": sid(3), "place": "app", "project": "0123456789ab", "model": "m-1",
                               "effort": "high", "flags": ["--remote-control", "-n"], "at": 12.5})
        got["flags"].append("x")                                       # 写しを変えても台帳の読みは変わらない
        self.assertEqual(oh.ledger_get(self.k_own)["flags"], ["--remote-control", "-n"])
        self.assertEqual(oh.ledger_keys(), frozenset({self.k_own}))
        self.assertIsNone(oh.ledger_get("tmux:aioffice:1:2:%9"))
        self.assertIsNone(oh.ledger_get("not-a-key"))
        self.w.write_ledger({self.k_own: {"sid": "../bad id", "place": "elsewhere", "project": "ZZ"}})
        self.assertEqual({k: oh.ledger_get(self.k_own)[k] for k in ("sid", "place", "project")},
                         {"sid": "", "place": "app", "project": ""})

    def test_a_huge_number_in_one_row_does_not_empty_the_map(self):
        """差し戻し 12: 台帳の at が浮動小数に収まらない整数でも、その欄だけ既定へ戻す（正常な会話を巻き込まない）。"""
        self.w.write_ledger(raw=json.dumps({"v": 1, "windows": {self.k_own: {"sid": sid(3), "at": 10 ** 400}}}))
        self.assertEqual(oh.ledger_get(self.k_own)["at"], 0.0)
        self.assertEqual(oh.ledger_get(self.k_own)["sid"], sid(3))
        h = oh.snapshot()
        self.assertTrue(h.ok)
        self.assertTrue(h.by_sid[sid(3)].in_ledger)

    def test_unlisted_is_stale_while_unconfirmed_and_expires(self):
        """差し戻し 8: 確かめられない間の unlisted は stale に入り、確かめた時刻から STALE_MAX を過ぎたら外れる。"""
        k2 = "tmux:claude:900:%d:%%1" % START
        self.w.write_ledger({k2: {"sid": sid(7)}})
        clock = [1000.0]
        with mock.patch.object(oh, "_mono", lambda: clock[0]):
            h = oh.snapshot()
            self.assertEqual((h.unlisted, h.stale), ({sid(7): k2}, frozenset()))
            self.w.set("claude", fail=True)                            # その pane のソケットを確かめられない
            clock[0] += 10
            h = oh.snapshot()
            self.assertEqual(h.unlisted, {sid(7): k2})
            self.assertIn(sid(7), h.stale)
            self.w.state["live"] = scb._live_failed("timeout", 0.0)   # 一覧も読めない（最後の値で見せる回）
            clock[0] += 10
            h = oh.snapshot()
            self.assertEqual(h.unlisted, {sid(7): k2})
            self.assertIn(sid(7), h.stale)
            clock[0] += oh.STALE_MAX
            h = oh.snapshot()
        self.assertEqual(h.unlisted, {})                               # 確かめられないまま STALE_MAX を過ぎたら外す

    def test_no_tmux_keeps_the_last_mapping_as_stale(self):
        """差し戻し 2-8: 台帳の pane を確かめるのに tmux が要るのに実体が使えない＝照会の失敗（直前の対応を期限まで残す）。"""
        k2 = "tmux:claude:900:%d:%%1" % START
        self.w.write_ledger({k2: {"sid": sid(7)}})
        clock = [1000.0]
        with mock.patch.object(oh, "_mono", lambda: clock[0]):
            h = oh.snapshot()
            self.assertEqual(h.unlisted, {sid(7): k2})
            mine = h.by_sid[sid(1)]
            self.w.config = {"tmuxBin": "/nonexistent/tmux"}
            clock[0] += 10
            h = oh.snapshot()
            self.assertFalse(h.ok)
            self.assertIn("no_tmux", oh.hosts_json(max_age=10)["why"])
            self.assertEqual(h.unlisted, {sid(7): k2})
            self.assertEqual(h.by_sid[sid(1)], mine)
            self.assertTrue({sid(1), sid(7)} <= h.stale)
            clock[0] += oh.STALE_MAX
            h = oh.snapshot()
        self.assertEqual(h.unlisted, {})
        self.assertIsNone(h.by_sid[sid(1)].key)
        self.assertEqual(self.w.commands(), ["list-panes", "list-panes"])   # 実体が使えない間は照会していない

    def test_unreadable_socket_folder_keeps_unlisted_as_stale(self):
        """差し戻し 8: ソケットのフォルダごと読めない回も、確かめられない unlisted は落とさずに stale で残す。"""
        k2 = "tmux:claude:900:%d:%%1" % START
        self.w.write_ledger({k2: {"sid": sid(7)}})
        self.assertEqual(oh.snapshot().unlisted, {sid(7): k2})
        os.chmod(str(self.w.sockdir), 0)
        self.addCleanup(os.chmod, str(self.w.sockdir), 0o700)
        h = oh.snapshot()
        self.assertIn("dir", oh.hosts_json(max_age=10)["why"])
        self.assertEqual(h.unlisted, {sid(7): k2})
        self.assertIn(sid(7), h.stale)


class FreshnessTest(_Case):
    """④ max_age は使い回す・newer_than は引き直す・照会の失敗は ok が偽で最後の値を stale で。"""

    def setUp(self):
        text, panes, pairs = twelve_windows()
        self.pairs = pairs
        self.w = self.world(text, pairs)
        self.w.set("claude", panes=panes)

    def counts(self):
        return len(self.w.live.calls), len(self.w.tree.calls), len(self.w.commands())

    def test_max_age_reuses_and_newer_than_requeries(self):
        oh.snapshot(max_age=10)
        self.assertEqual(self.counts(), (1, 1, 1))
        oh.snapshot(max_age=10)
        oh.hosts_json()                                                # TTL（10 秒）の中＝使い回す
        self.assertEqual(self.counts(), (1, 1, 1))
        oh.snapshot(max_age=10, newer_than=time.monotonic())           # キャッシュがあっても引き直す
        self.assertEqual(self.counts(), (2, 2, 2))
        self.assertIsNotNone(self.w.live.calls[-1]["newer_than"])      # 一覧も同じ鮮度で引く
        h = oh.resolve_host(sid(1), newer_than=time.monotonic())
        self.assertEqual(self.counts(), (3, 3, 3))
        self.assertEqual((set(h.by_sid), h.unlisted, h.ok), ({sid(1)}, {}, True))
        oh.resolve_host(sid(1))                                        # newer_than が無くても使い回さない（行動の前の確かめ）
        self.assertEqual(self.counts(), (4, 4, 4))
        oh.snapshot()                                                  # どちらも無ければ呼んだ時刻以降
        self.assertEqual(self.counts(), (5, 5, 5))
        self.assertEqual(oh.resolve_host("nobody-0000").by_sid, {})

    def test_failed_query_keeps_the_last_value_as_stale(self):
        first = oh.snapshot()
        self.assertTrue(first.ok)
        self.w.set("claude", fail=True)
        h = oh.snapshot(newer_than=time.monotonic())
        self.assertFalse(h.ok)
        self.assertEqual(h.stale, frozenset(s for _p, s in self.pairs))
        self.assertEqual(h.by_sid, first.by_sid)                       # 最後の値（鍵も窓も）を stale で
        j = oh.hosts_json(max_age=10)
        self.assertFalse(j["ok"])
        self.assertIn("query", j["why"])
        self.assertTrue(all(row["stale"] for row in j["hosts"].values()))
        self.assertEqual([s["ok"] for s in j["tmux"]["sockets"]], [False])
        self.w.set("claude", fail=False)
        h = oh.snapshot(newer_than=time.monotonic())
        self.assertEqual((h.ok, h.stale), (True, frozenset()))

    def test_shape_change_and_failed_tree_or_list_are_stale(self):
        first = oh.snapshot()
        self.w.set("claude", panes=["not\tthe\tshape"])                # 形が変わった＝照会の失敗
        h = oh.snapshot(newer_than=time.monotonic())
        self.assertEqual((h.ok, h.by_sid), (False, first.by_sid))
        self.assertEqual(len(h.stale), 12)
        text, panes, pairs = twelve_windows()
        self.w.set("claude", panes=panes)
        self.w.state["tree"] = None                                    # ps が読めない
        h = oh.snapshot(newer_than=time.monotonic())
        self.assertEqual((h.ok, h.by_sid, len(h.stale)), (False, first.by_sid, 12))
        self.w.state["tree"] = sp.parse_ps(text)
        self.w.state["live"] = scb._live_failed("timeout", 0.0)       # 一覧が読めない
        h = oh.snapshot(newer_than=time.monotonic())
        self.assertEqual((h.ok, h.by_sid, len(h.stale)), (False, first.by_sid, 12))
        self.assertIn("live:timeout", oh.hosts_json(max_age=10)["why"])

    def test_rows_missing_from_an_incomplete_list_stay_stale(self):
        """差し戻し 2-7: 一覧の形が破れて落ちた既存の行は、正常な引き直しか期限切れまで stale で残す（読めた行は更新する）。"""
        clock = [1000.0]
        with mock.patch.object(oh, "_mono", lambda: clock[0]):
            first = oh.snapshot()
            rows = [{"kind": "interactive", "pid": pid, "sessionId": s, "startedAt": 978000000000, "status": "idle"}
                    for pid, s in self.pairs if s != sid(2)]
            rows.append({"kind": "interactive", "sessionId": sid(2), "status": "idle"})     # sid(2) の行だけ pid が欠けた
            self.w.state["live"] = scb.parse_live(json.dumps(rows), at=0.0)
            clock[0] += 10
            h = oh.snapshot()
            self.assertFalse(h.ok)
            self.assertEqual(h.by_sid[sid(2)], first.by_sid[sid(2)])
            self.assertEqual(h.stale, frozenset({sid(2)}))             # 読めた行は更新（stale にしない）
            clock[0] += oh.STALE_MAX
            h = oh.snapshot()
            self.assertNotIn(sid(2), h.by_sid)                         # 期限を過ぎたら外す
            clock[0] += 10
            self.w.state["live"] = live_of(self.pairs)
            h = oh.snapshot()
            self.assertIn(sid(2), h.by_sid)
            self.w.state["live"] = live_of([p for p in self.pairs if p[1] != sid(2)])
            clock[0] += 10
            h = oh.snapshot()
        self.assertNotIn(sid(2), h.by_sid)                             # 正常な引き直しで無い＝閉じた会話

    def test_stale_values_expire(self):
        clock = [1000.0]
        with mock.patch.object(oh, "_mono", lambda: clock[0]):
            first = oh.snapshot()
            self.w.set("claude", fail=True)
            clock[0] += oh.STALE_MAX - 1
            h = oh.snapshot()
            self.assertEqual((len(h.stale), h.by_sid), (12, first.by_sid))
            clock[0] += 2
            h = oh.snapshot()
            reasons = {row["reason"] for row in oh.hosts_json(max_age=10)["hosts"].values()}
        self.assertFalse(h.ok)
        self.assertEqual(len(h.stale), 12)                             # この回に確かめられなかった会話のまま
        self.assertEqual({r.key for r in h.by_sid.values()}, {None})   # 古すぎる最後の値は見せない（窓は「確かめられない」）
        self.assertEqual(reasons, {"query"})

    def test_map_time_is_the_oldest_observation(self):
        """差し戻し 5: 地図の時刻は使った観測（一覧・木・tmux）の一番古い時刻。使い回した古い一覧を新しいと見なさない。"""
        clock, calls = [100.0], []

        def live(max_age=None, newer_than=None):
            calls.append((max_age, newer_than))
            return live_of(self.pairs)._replace(at=clock[0] - 5 if newer_than is None else clock[0])
        self.w.live.fn = live
        with mock.patch.object(oh, "_mono", lambda: clock[0]):
            h = oh.snapshot(max_age=10)
            self.assertEqual(h.at, 95.0)                               # 一覧は 5 秒前に始めた照会の使い回し
            oh.snapshot(max_age=10)
            self.assertEqual(len(calls), 1)
            h = oh.snapshot(newer_than=97.0)                           # 97 より古い一覧から作った地図は使わない
        self.assertEqual((len(calls), calls[-1]), (2, (None, 97.0)))
        self.assertEqual(h.at, 100.0)

    def test_a_waiter_does_not_take_an_older_map(self):
        """差し戻し 5: 走っている照会を待った後も、出来た地図を一番古い観測の時刻で見直す（開始時刻で受け取らない）。"""
        clock, calls, gate, first = [100.0], [], threading.Event(), [True]

        def live(max_age=None, newer_than=None):
            calls.append((max_age, newer_than))
            return live_of(self.pairs)._replace(at=90.0 if newer_than is None else newer_than)
        slow = self.w.tree.fn

        def tree():
            if first[0]:
                first[0] = False
                gate.wait(5)
            return slow()
        self.w.live.fn, self.w.tree.fn = live, tree
        out = {}
        with mock.patch.object(oh, "_mono", lambda: clock[0]):
            a = threading.Thread(target=lambda: out.setdefault("a", oh.snapshot(max_age=10)))
            a.start()
            time.sleep(0.2)
            clock[0] = 101.0
            b = threading.Thread(target=lambda: out.setdefault("b", oh.snapshot(newer_than=95.0)))
            b.start()
            time.sleep(0.2)
            gate.set()
            a.join(5)
            b.join(5)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1], (None, 95.0))
        self.assertGreaterEqual(out["b"].at, 95.0)

    def test_single_flight(self):
        gate = threading.Event()
        slow = self.w.tree.fn

        def tree():
            gate.wait(2)
            return slow()
        self.w.tree.fn = tree
        out = []
        threads = [threading.Thread(target=lambda: out.append(oh.snapshot(max_age=10))) for _ in range(4)]
        for th in threads:
            th.start()
        time.sleep(0.2)
        gate.set()
        for th in threads:
            th.join(5)
        self.assertEqual(len(out), 4)
        self.assertEqual(len(self.w.tree.calls), 1)                    # 4 本が同時に引いても照会は 1 本


class SwitchesTest(_Case):
    """止め札・tmux が無い・死んだソケット・試験の HOME では本物のフォルダを見ない・実体の道筋の決め方。"""

    def test_stop_file_sends_nothing_to_tmux(self):
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        (w.home / ".claude" / oh.OFF_NAME).write_text("", encoding="utf-8")
        h = oh.snapshot()
        self.assertEqual(w.commands(), [])
        self.assertFalse(h.ok)
        self.assertEqual({r.key for r in h.by_sid.values()}, {None})
        self.assertEqual({row["reason"] for row in oh.hosts_json(max_age=10)["hosts"].values()}, {"off"})
        self.assertEqual(oh._tmux(w.path("claude"), "list-panes", "-a"), (None, ""))

    def test_no_tmux_binary(self):
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs, config={"tmuxBin": "/nonexistent/tmux"})
        h = oh.snapshot()
        self.assertEqual(w.commands(), [])
        self.assertFalse(h.ok)
        self.assertIn("no_tmux", oh.hosts_json(max_age=10)["why"])

    def test_dead_and_foreign_sockets_are_not_queried(self):
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        w.dead_socket("zs-selftest-1")
        (w.sockdir / "not-a-socket").write_text("x", encoding="utf-8")
        (w.sockdir / "bad name!").write_text("x", encoding="utf-8")
        oh.snapshot()
        self.assertEqual(sorted({os.path.basename(a[1]) for a in w.argvs()}), ["claude"])
        self.assertEqual(oh._tmux(w.base / "elsewhere", "list-panes"), (None, ""))   # 地図のフォルダの外は打たない

    def test_test_home_never_looks_at_the_real_folder(self):
        with mock.patch.dict(os.environ, {"OFFICE_HOME": "/fixture/home"}):
            os.environ.pop("OFFICE_TMUX_DIR", None)
            self.assertIsNone(oh.socket_dir())
            self.assertEqual(oh._sockets(oh.socket_dir(), time.monotonic() + 1.0), ([], [], ""))
        with mock.patch.dict(os.environ, {"OFFICE_TMUX_DIR": "/fixture/s"}):
            self.assertEqual(oh.socket_dir(), Path("/fixture/s"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(oh.socket_dir(), Path("/tmp") / ("tmux-%d" % os.getuid()))

    def test_tmux_bin_choice(self):
        w = FakeTmuxWorld(self)
        self.assertEqual(oh._tmux_bin(), str(w.bin))                  # 設定 tmuxBin（絶対の道筋）
        w.config = {"tmuxBin": "tmux"}
        self.assertIsNone(oh._tmux_bin())                              # 相対の道筋は使わない
        w.config = {"tmuxBin": str(w.bindir / "fake_tmux.py")}
        self.assertIsNone(oh._tmux_bin())                              # 実行できない物は使わない（別の tmux へ替えない）
        w.config = {}
        with mock.patch.dict(os.environ, {"PATH": str(w.bindir)}):
            self.assertEqual(oh._tmux_bin(), str(w.bin))               # 既定は PATH（と既知の置き場）
        with mock.patch.dict(os.environ, {"OFFICE_TMUX_BIN": str(w.bin)}):
            w.config = {"tmuxBin": "/nonexistent/tmux"}
            self.assertEqual(oh._tmux_bin(), str(w.bin))               # 試験の注入口が先

    def test_probe_tells_gone_from_unknown(self):
        """差し戻し 9: connect の答えを「無い・断られた（gone）」と「判断できない（unknown）」に分ける。"""
        w = FakeTmuxWorld(self, sockets=("alive", "locked"))
        w.dead_socket("dead")
        os.chmod(str(w.path("locked")), 0)                             # 自分の物でも書けない＝権限の誤り
        self.assertEqual(oh._probe(w.path("alive"), 0.2), "alive")
        self.assertEqual(oh._probe(w.path("dead"), 0.2), "gone")      # ECONNREFUSED
        self.assertEqual(oh._probe(w.path("missing"), 0.2), "gone")   # ENOENT
        self.assertEqual(oh._probe(w.path("locked"), 0.2), "unknown")  # EACCES

        class Slow(object):
            def __init__(self, *a):
                pass

            def settimeout(self, t):
                pass

            def connect(self, path):
                raise socket.timeout("timed out")

            def close(self):
                pass
        with mock.patch.object(oh.socket, "socket", Slow):
            self.assertEqual(oh._probe(w.path("alive"), 0.2), "unknown")   # 時間切れ

    def test_unknown_socket_is_a_query_failure(self):
        """差し戻し 9: 判断できないソケットはそのソケットの照会の失敗＝前回まで見えていた窓の対応を黙って失わない（stale）。"""
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        first = oh.snapshot()
        os.chmod(str(w.path("claude")), 0)
        h = oh.snapshot()
        self.assertFalse(h.ok)
        self.assertEqual((h.by_sid, len(h.stale)), (first.by_sid, 12))
        j = oh.hosts_json(max_age=10)
        self.assertEqual([(s["name"], s["ok"]) for s in j["tmux"]["sockets"]], [("claude", False)])
        self.assertEqual(w.commands(), ["list-panes"])                 # 判断できないソケットへは照会もしない

    def test_one_deadline_for_probes_and_queries(self):
        """差し戻し 10: 探索から 1 本の締切。各 connect と各子には「残り」と「個別の上限」の短い方を渡す。"""
        FakeTmuxWorld(self, sockets=("a1", "a2", "a3"))
        clock, probes, queries = [100.0], [], []

        def probe(path, timeout):
            probes.append(round(timeout, 3))
            clock[0] += 0.15
            return "alive"

        def run(argv, timeout, env, limit=None):
            queries.append(round(timeout, 3))
            clock[0] += 0.7
            return 0, b"", b"", ""
        with mock.patch.object(oh, "_mono", lambda: clock[0]), mock.patch.object(oh, "QUERY_BUDGET", 1.0), \
                mock.patch.object(oh, "_probe", side_effect=probe), \
                mock.patch.object(oh.office_proc, "run_capture", side_effect=run):
            snap = oh._get(None, None)
        self.assertEqual(probes, [0.2, 0.2, 0.2])
        self.assertEqual(queries, [0.55])                              # 2 本目からは締切を過ぎた＝起こさない
        self.assertEqual([(s["name"], s["ok"]) for s in snap.sockets], [("a1", True), ("a2", False), ("a3", False)])
        self.assertFalse(snap.hosts.ok)

    def test_probes_share_the_same_deadline(self):
        """差し戻し 10: connect も同じ締切の中（残りが短ければ短い上限・締切を過ぎたら判断できない＝照会の失敗）。"""
        FakeTmuxWorld(self, sockets=("a1", "a2", "a3", "a4"))
        clock, probes = [100.0], []

        def probe(path, timeout):
            probes.append(round(timeout, 3))
            clock[0] += 0.45
            return "alive"
        with mock.patch.object(oh, "_mono", lambda: clock[0]), mock.patch.object(oh, "QUERY_BUDGET", 1.0), \
                mock.patch.object(oh, "_probe", side_effect=probe), \
                mock.patch.object(oh.office_proc, "run_capture", return_value=(0, b"", b"", "")) as run:
            snap = oh._get(None, None)
        self.assertEqual(probes, [0.2, 0.2, 0.1])                       # 3 本目は残り 0.1 秒＝短い方
        self.assertEqual(run.call_count, 0)                            # connect で締切を使い切った＝子は起こさない
        self.assertEqual([(s["name"], s["ok"]) for s in snap.sockets],
                         [("a1", False), ("a2", False), ("a3", False), ("a4", False)])

    def test_unreadable_entries_are_unknown_not_absent(self):
        """差し戻し 2-9: 列挙の後の lstat が権限や I/O の誤り＝判断できない（照会の失敗）。消えた（ENOENT）だけが無い。"""
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        first = oh.snapshot()
        os.chmod(str(w.sockdir), 0o400)                                # 一覧は読めるが中の項目の lstat は権限の誤り
        self.addCleanup(os.chmod, str(w.sockdir), 0o700)
        h = oh.snapshot()
        self.assertFalse(h.ok)
        self.assertEqual((h.by_sid, len(h.stale)), (first.by_sid, 12))
        os.chmod(str(w.sockdir), 0o700)
        real = os.lstat

        def broken(path, *a, **kw):
            if str(path).startswith(str(w.sockdir) + os.sep):
                raise OSError(errno.EIO, "I/O error")
            return real(path, *a, **kw)
        with mock.patch.object(oh.os, "lstat", side_effect=broken):
            h = oh.snapshot()
        self.assertFalse(h.ok)
        self.assertEqual(len(h.stale), 12)

        def vanished(path, *a, **kw):
            if str(path).startswith(str(w.sockdir) + os.sep):
                raise FileNotFoundError(errno.ENOENT, "gone")
            return real(path, *a, **kw)
        with mock.patch.object(oh.os, "lstat", side_effect=vanished):
            h = oh.snapshot()
        self.assertTrue(h.ok)                                          # 列挙の後に消えた＝ソケットは無い（照会の成功）
        self.assertEqual(h.stale, frozenset())

    def test_tmux_child_env_is_minimal(self):
        text, panes, pairs = twelve_windows()
        w = self.world(text, pairs)
        w.set("claude", panes=panes)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x", "TMUX": "/tmp/x,1,0"}):
            oh.snapshot()
        envs = [set(e["env"]) for e in w.log()]
        self.assertTrue(envs)
        for names in envs:
            self.assertFalse(names & {"ANTHROPIC_API_KEY", "TMUX", "TMUX_PANE"})
            self.assertTrue({"PATH", "HOME", "LANG", "TERM"} <= names)


class ApiTest(_Case):
    """⑤ GET /api/hosts と office_json。office_server をその場で読む（一時 HOME・ポートを取らない）。"""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="hosts_api_")
        cls.addClassCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / ".claude").mkdir()
        (home / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(home), "OFFICE_DATA": str(home), "OFFICE_CONFIG": str(home / "office_config.json"),
            "OFFICE_LANG": "ja", "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_TIMELINE": "0",
            "OFFICE_FAKE_NOTIFY": str(home / "notify.log"), "OFFICE_FAKE_MAC_IDLE": "0"})
        env.start()
        cls.addClassCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("office_server_hosts_t", ROOT / "server" / "office_server.py")
        cls.office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.office)
        cls.addClassCleanup(cls.office.office_pty.close_all)

    def setUp(self):
        self.assertIs(self.office.office_hosts, oh)
        self.w = self.world(two_sockets_tree(), [(1001, sid(1)), (710, sid(3)), (803, sid(4))],
                            sockets=("claude", "aioffice"))
        self.w.set("claude", panes=[pane(900, START, "%0", 1000, "@0")])
        self.w.set("aioffice", panes=[pane(700, START + 100, "%0", 710, "@0", attached=0, session="aio-1")])
        self.w.write_ledger({"tmux:aioffice:700:%d:%%0" % (START + 100): {"sid": sid(3)}})

    def get(self, path, headers=None, client="127.0.0.1"):
        hd = {"Host": "127.0.0.1:4780", "X-Office-Local": "1"}
        for k, v in (headers or {}).items():
            if v is None:
                hd.pop(k, None)
            else:
                hd[k] = v
        msg = http.client.HTTPMessage()
        for k, v in hd.items():
            msg[k] = v
        h = self.office.Handler.__new__(self.office.Handler)
        h.path, h.command, h.request_version = path, "GET", "HTTP/1.1"
        h.requestline = "GET %s HTTP/1.1" % path
        h.client_address = (client, 50000)
        h.headers, h.rfile, h.wfile = msg, io.BytesIO(b""), io.BytesIO()
        h.do_GET()
        head, _, rest = h.wfile.getvalue().partition(b"\r\n\r\n")
        code = int(head.split(b"\r\n", 1)[0].split()[1])
        try:
            return code, (json.loads(rest) if rest else None)
        except ValueError:
            return code, None

    def test_get_needs_loopback_and_the_local_header(self):
        self.assertEqual(self.get("/api/hosts", {"X-Office-Local": None})[0], 403)
        self.assertEqual(self.get("/api/hosts", client="192.168.1.5")[0], 403)
        self.assertEqual(self.get("/api/hosts", {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.get("/api/hosts", {"Host": "evil.example"})[0], 403)
        self.assertEqual(self.w.commands(), [])                        # 断った要求は照会しない

    def test_shape_has_own_and_in_ledger(self):
        code, body = self.get("/api/hosts")
        self.assertEqual(code, 200)
        self.assertEqual(set(body), {"ts", "ok", "why", "tmux", "hosts", "unlisted", "peeks"})
        self.assertEqual(set(body["tmux"]), {"bin", "sockets"})
        self.assertEqual(body["peeks"], [])
        want = {"kind", "key", "sock", "own", "in_ledger", "server", "win", "pane", "size", "reason", "stale"}
        for row in body["hosts"].values():
            self.assertEqual(set(row), want)
        mine, app, gui = body["hosts"][sid(1)], body["hosts"][sid(3)], body["hosts"][sid(4)]
        self.assertEqual((mine["own"], mine["in_ledger"], mine["server"]), (False, False, {"pid": 900, "start": START}))
        self.assertEqual((app["own"], app["in_ledger"], app["key"]), (True, True, "tmux:aioffice:700:%d:%%0" % (START + 100)))
        self.assertEqual((gui["kind"], gui["key"], gui["own"], gui["in_ledger"]), ("gui", None, False, False))
        text = json.dumps(dict(body, tmux={"sockets": body["tmux"]["sockets"]}), ensure_ascii=False)
        self.assertNotIn("main", text)                                 # tmux のセッションの名前は出さない
        self.assertNotIn("aio-1", text)
        self.assertNotIn("claude -", text)                             # ps の引数は出さない

    def test_map_is_not_in_office_json(self):
        self.get("/api/hosts")
        data = self.office.office_json()
        self.assertNotIn("hosts", data)
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("tmux:", text)
        self.assertNotIn("in_ledger", text)
        # 中継へ出す表（relay_agent._ALLOW_TOP）にも無い（等号のピンは tests/test_boss_gate.py）。字面で見る＝読み込まない
        tree = ast.parse((ROOT / "server" / "relay_agent.py").read_text(encoding="utf-8"))
        allow = next(n for n in tree.body if isinstance(n, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "_ALLOW_TOP" for t in n.targets))
        words = {c.value for c in ast.walk(allow.value) if isinstance(c, ast.Constant)}
        self.assertIn("employees", words)
        self.assertFalse(words & {"hosts", "tmux", "unlisted", "peeks"})

    def test_nothing_is_queried_until_asked(self):
        """画面が見ていない間は照会 0: import と office_json（走査）では tmux も一覧も ps も呼ばない。"""
        for _ in range(3):
            self.office.office_json()
        self.assertEqual((self.w.commands(), self.w.live.calls, self.w.tree.calls), ([], [], []))
        self.get("/api/hosts")
        self.assertEqual(self.w.commands(), ["list-panes", "list-panes"])
        self.get("/api/hosts")                                         # TTL（10 秒）の中は使い回す
        self.assertEqual(len(self.w.commands()), 2)


class ReadOnlyTest(unittest.TestCase):
    """⑥ office_hosts.py は読むだけ: 書く・作る・消す・裏のスレッドを起こす口が無い・office_server を import しない。"""

    NEVER_ATTRS = frozenset({"write", "replace", "rename", "unlink", "remove", "mkdir", "makedirs", "rmdir",
                             "write_text", "write_bytes", "touch", "chmod", "fchmod", "chown", "symlink", "link",
                             "truncate", "ftruncate", "dump", "Thread", "Timer", "start_new_thread", "mkfifo",
                             "utime", "rmtree", "copyfile", "move", "NamedTemporaryFile", "mkstemp", "mkdtemp",
                             "atomic_write_json", "file_flock", "system", "popen", "Popen", "spawn", "fork"})
    WRITE_FLAGS = frozenset({"O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND"})
    BAD_IMPORTS = frozenset({"subprocess", "pty", "multiprocessing", "office_server", "office_host_ops", "office_pty",
                             "office_common", "relay_agent", "mcp_office"})

    def check(self, text):
        tree = ast.parse(text)
        bad = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                bad += [a.name for a in node.names if a.name.split(".")[0] in self.BAD_IMPORTS]
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in self.BAD_IMPORTS:
                bad.append(node.module)
            elif isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Name) and f.id in ("open", "exec", "eval", "__import__"):
                    bad.append(f.id)
                elif isinstance(f, ast.Attribute) and f.attr in self.NEVER_ATTRS:
                    bad.append(f.attr)
                elif isinstance(f, ast.Attribute) and f.attr == "open" and isinstance(f.value, ast.Name) \
                        and f.value.id == "os":
                    flags = {n.attr for a in node.args[1:] for n in ast.walk(a) if isinstance(n, ast.Attribute)}
                    if "O_RDONLY" not in flags or flags & self.WRITE_FLAGS:
                        bad.append("os.open(書く)")
        return bad

    def test_module_only_reads(self):
        self.assertEqual(self.check(SRC.read_text(encoding="utf-8")), [])

    def test_the_checker_catches_writes(self):
        src = SRC.read_text(encoding="utf-8")
        for why, extra in (("台帳を書く", "\n\ndef _w(p):\n    p.write_text('x')\n"),
                           ("裏のスレッド", "\n\ndef _t():\n    threading.Thread(target=print).start()\n"),
                           ("書く os.open", "\n\ndef _o(p):\n    os.open(p, os.O_WRONLY | os.O_CREAT)\n"),
                           ("子を起こす口", "\nimport subprocess\n"),
                           ("office_server", "\nimport office_server\n")):
            with self.subTest(why):
                self.assertTrue(self.check(src + extra), why)


class RealTmuxTest(unittest.TestCase):
    """⑦ 本物の tmux（一時フォルダの使い捨てのソケットだけ・終わったら kill-server してフォルダごと消す）。"""

    def setUp(self):
        self.w = FakeTmuxWorld(self, sockets=())
        self.a = Disposable(self, self.w.sockdir, oh.TYPE_A_SOCKET, self.w.home)
        self.u = Disposable(self, self.w.sockdir, "user1", self.w.home)
        self.w.config = {"tmuxBin": self.a.bin}

    def child_of(self, tree, pid):
        kids = [p for p in tree.values() if p.ppid == pid]
        return kids[0].pid if kids else None

    def start(self, server, session):
        r = server.start(session, "/bin/sh", "-c", "sleep 60; true")
        if r.returncode != 0:
            self.skipTest("使い捨ての tmux を起こせない: %s" % r.stderr.strip()[:80])
        r = server.run("display-message", "-p", "#{pid}\t#{start_time}\t#{pane_pid}")
        try:
            spid, start, pane_pid = (int(x) for x in r.stdout.split())
        except ValueError:                                             # 書式を出さない古い tmux（地図の下限は R142-P9）
            self.skipTest("この tmux は #{pid}・#{start_time}・#{pane_pid} を出さない")
        for _ in range(40):
            tree = sp.read_tree()
            kid = self.child_of(tree or {}, pane_pid)
            if kid:
                return spid, start, kid
            time.sleep(0.05)
        self.fail("pane の子（sleep）が見えない")

    def attach(self, server, session):
        """使い捨てのサーバーに pty でクライアントを 1 本付ける → (クライアントの pid, tty)。後始末で止める。"""
        master, slave = os.openpty()
        proc = subprocess.Popen([server.bin, "-S", str(server.path), "attach", "-t", "=" + session], stdin=slave,
                                stdout=slave, stderr=slave, env=dict(server.env, TERM="xterm-256color"),
                                start_new_session=True, close_fds=True)
        os.close(slave)
        stop = threading.Event()

        def drain():
            while not stop.is_set():
                try:
                    ready, _, _ = select.select([master], [], [], 0.1)
                    if ready and not os.read(master, 65536):
                        break
                except OSError:
                    break
        th = threading.Thread(target=drain, daemon=True)
        th.start()

        def cleanup():
            stop.set()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(3)
            th.join(1)
            os.close(master)
        self.addCleanup(cleanup)
        for _ in range(100):
            words = server.run("list-clients", "-F", "#{client_pid}\t#{client_tty}").stdout.split()
            if str(proc.pid) in words:
                return proc.pid, words[words.index(str(proc.pid)) + 1].replace("/dev/", "")
            time.sleep(0.05)
        self.skipTest("使い捨ての tmux にクライアントを付けられない")

    def test_real_servers_keys_and_qualified_select(self):
        a_pid, a_start, a_kid = self.start(self.a, "t1")
        u_pid, u_start, u_kid = self.start(self.u, "t2")
        rows = [(a_kid, sid(1)), (u_kid, sid(2))]
        prev = oh.configure(live=lambda max_age=None, newer_than=None: live_of(rows)._replace(at=oh._mono()),
                            tree=None)
        self.addCleanup(oh.configure, **prev)
        oh._reset()
        h = oh.snapshot()
        self.assertTrue(h.ok, oh.hosts_json(max_age=10)["why"])
        own, mine = h.by_sid[sid(1)], h.by_sid[sid(2)]
        self.assertEqual((own.kind, own.key, own.own, own.win, own.pane, own.size),
                         ("tmux", "tmux:aioffice:%d:%d:%%0" % (a_pid, a_start), True, "@0", "%0", (80, 24)))
        self.assertEqual((mine.key, mine.own), ("tmux:user1:%d:%d:%%0" % (u_pid, u_start), False))   # 同じ %0 でも別の鍵
        # 書く命令: 本人のソケットへ修飾つきの select-window は通る・修飾の無い宛先と型 A へは打たない
        real = office_proc.run_capture
        seen = []

        def spy(argv, timeout, env, limit=office_proc.OUT_MAX):
            seen.append(list(argv)[3:])
            return real(argv, timeout, env, limit)
        cpid, ctty = self.attach(self.u, "t2")                         # 本物のクライアント（pty）を 1 本付ける
        plan = {"path": str(self.u.path), "target": "=t2:@0", "server": (u_pid, u_start), "pane": "%0",
                "client": (cpid, ctty)}
        with mock.patch.object(office_proc, "run_capture", side_effect=spy):
            self.assertEqual(oh.select_window(sid(2), plan), "ok")
            self.assertEqual(oh.select_window(sid(3), dict(plan, target="@0")), "failed")
            self.assertEqual(oh.select_window(sid(4), dict(plan, path=str(self.a.path), target="=t1:@0",
                                                           server=(a_pid, a_start))), "failed")
            self.assertEqual(oh.select_window(sid(5), dict(plan, server=(u_pid + 1, u_start))), "changed")
            self.assertEqual(oh.select_window(sid(6), dict(plan, client=(cpid + 1, ctty))), "changed")
        # 打つ直前に読み取りで確かめる: 同じサーバー・同じ窓に同じ pane（隠れていない）・同じクライアントが同じセッション
        lp = ["list-panes", "-t", "=t2:@0", "-F", oh.PANE_FMT]
        lc = ["list-clients", "-F", oh.CLIENT_FMT]
        self.assertEqual(seen, [lp, lc, ["select-window", "-t", "=t2:@0"], lp, lp, lc])
        # 差し戻し 2-4: 本物の tmux で、ほかの pane を拡大表示すると対象の pane は hidden（読むのは書式の欄だけ）
        self.assertEqual(self.u.run("split-window", "-d", "-t", "=t2:@0", "/bin/sleep", "60").returncode, 0)
        panes = self.u.run("list-panes", "-t", "=t2:@0", "-F", "#{pane_id}").stdout.split()
        other = [p for p in panes if p != "%0"][0]
        self.assertEqual(self.u.run("resize-pane", "-Z", "-t", other).returncode, 0)    # 試験の道具が使い捨てのサーバーで
        oh._reset()
        self.assertEqual(oh.hosts_json(max_age=0)["hosts"][sid(2)]["reason"], "hidden")
        self.assertEqual(self.u.run("resize-pane", "-Z", "-t", other).returncode, 0)
        oh._reset()
        self.assertEqual(oh.hosts_json(max_age=0)["hosts"][sid(2)]["reason"], "panes")
        # サーバーを立て直すと、同じ %0 でも鍵が変わる
        self.u.kill()
        u2_pid, u2_start, u2_kid = self.start(self.u, "t2")
        rows[1] = (u2_kid, sid(2))
        oh._reset()
        again = oh.snapshot().by_sid[sid(2)]
        self.assertEqual(again.pane, "%0")
        self.assertNotEqual(again.key, mine.key)
        self.assertEqual(again.key, "tmux:user1:%d:%d:%%0" % (u2_pid, u2_start))


if __name__ == "__main__":
    unittest.main()
