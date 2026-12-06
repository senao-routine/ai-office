# -*- coding: utf-8 -*-
"""端末と会話の結び（R144-M3-S1c・正本= docs/session-identity.md 13 節・計画 3.1.3／3.2 の R2-4・N7）。

/clear は同じ pid のまま sessionId だけが替わる（F3）＝端末の session を一覧（claude agents --json）の pid の行で結び直す。
  - link_for_term（純関数）: pid の完全一致の行を先に・次に前に結んだ書き手（writer）の行（今もこの端末の中に居るときだけ）・まだ一度も
    結んでいない端末だけ端末の中の子の行のうち起動時の会話（session）の行＝claude -p を初回の書き手にしない・結んだ端末は中のほかの子へ
    付け替えない・照会の失敗・形違い・行 2 本・シェルの端末・Codex の端末（S2b-1 まで）は結ばない
  - Term.relink（本物の pty）: 正の観測だけで書く・子が生きていて pid が同じとき（挟み撃ちの後ろ側）だけ・sid の無い回は何も書き換えない・
    結んだ行の pid（書き手）はメモリだけ
  - Term.owned_pids: ps は入力のロックの外で待つ（打鍵・大きさの変更を止めない）・待つ間に子が終わったら空
  - Term.public: session・結びの状態・観測の時刻を 1 回のロックで写す（間の relink で実在しなかった組を返さない）
  - term_link_once（常駐の 1 回分）: 生きた Claude 端末が 0 本なら照会 0 回・読み手は read_live の 1 本（_agents_reader の実体と最小の環境・
    新しい照会）・/clear の追従・照会の失敗で結びを外さない（test_failed_query_keeps_links）・包みの子の claude を端末の中の pid で結ぶ・
    包みの中の書き手を覚える（行が一時的に消えても claude -p の子へ移らない）
  - /api/term/list に足すのは linkState・identityAgeSec だけ（pid・argv・cwd は載せない）
本物の claude は起こさない（子は /bin/sleep・/bin/sh・一覧は parse_live に渡した偽の行）。
"""
import importlib.util
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
S0, S1, S2 = ("0b0e0000-0000-4000-8000-%012d" % n for n in (10, 11, 12))
CHILD = "0b0e0000-0000-4000-8000-000000000099"
NO_PID = 2 ** 30 - 1          # 偽の名簿・書き手に使う pid（どの OS の pid の上限よりも大きい＝実在のプロセスに当たらない）
ENV = {"PATH": "/usr/bin:/bin", "HOME": tempfile.gettempdir(), "LANG": "C", "TERM": "xterm-256color", "PS1": "$ "}


def load_office():
    """一時 HOME（OFFICE_HOME＝試験の側の注入・test_scan_office と同じ形でこのプロセスの間は差したまま）で常駐のモジュールを読む。"""
    tmp = tempfile.TemporaryDirectory(prefix="office_term_link_")
    os.environ["OFFICE_HOME"] = tmp.name
    spec = importlib.util.spec_from_file_location("office_server_term_link", ROOT / "server" / "office_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, tmp


office, _TMP = load_office()
si = office.session_identity
scb = office.source_claude_bg
pty = office.office_pty


def row(pid, sid, **extra):
    return {"kind": "interactive", "pid": pid, "sessionId": sid, "startedAt": 978307200000, "status": "idle",
            "cwd": "/fixture/1", "name": "s-1", **extra}


def live(*rows, at=1.0):
    return scb.parse_live(json.dumps(list(rows)), at=at)


def view(pid, kind="claude", owned=(), writer=None, alive=True, session=S0, tid="t" * 16):
    return si.TermView(tid, kind, pid, alive, session, frozenset(owned), writer)


class LinkForTermTest(unittest.TestCase):
    def test_link_prefers_exact_pid_over_children(self):
        """端末の claude（pid 100）が claude -p の子（200）を動かしている間も、完全一致の行が先＝/clear の追従が止まらない。"""
        owned = (100, 200)
        for rows in ((row(100, S1), row(200, CHILD)), (row(200, CHILD), row(100, S1))):
            self.assertEqual(si.link_for_term(view(100, owned=owned), live(*rows)), S1)
        self.assertEqual(si.link_for_term(view(100, owned=owned, writer=100), live(row(100, S2), row(200, CHILD))), S2)

    def test_unique_child_row_links_only_until_the_term_is_linked(self):
        """包み（shim・node）の子が claude のとき＝まだ一度も結んでいない端末は、端末の中の子の行のうち起動時の会話（session＝S0）の行で
        結ぶ。前に端末の pid の行で結んだ後は中の子で結ばない（端末の claude は pid 自身＝中の子の行は claude -p など別の会話）。"""
        self.assertEqual(si.link_for_term(view(100, owned=(100, 200)), live(row(200, S0))), S0)
        self.assertIsNone(si.link_for_term(view(100, owned=(100, 200), writer=100), live(row(200, S0))))
        self.assertIsNone(si.link_for_term(view(100, owned=(100, 200, 300)), live(row(200, S0), row(300, S0))), "起動時の会話の行が 2 本")
        self.assertIsNone(si.link_for_term(view(100, owned=()), live(row(200, S0))), "中の pid を読まなかった回は結ばない")
        self.assertIsNone(si.link_for_term(view(100, owned=(100,)), live(row(200, S0))), "端末の外の行で結ばない")

    def test_first_link_through_a_child_needs_the_launch_session(self):
        """見直し 2 回目（high）: まだ結んでいない包みの端末で、起動時の会話（S0）の行がまだ無く、同じ端末の claude -p（別の会話）の行だけが
        ある回は結ばない（unseen のまま・書き手にしない）。起動時の会話の行が現れたら、claude -p の行が並んでいてもその行で結ぶ。"""
        wrapper = view(100, owned=(100, 200, 300))
        self.assertIsNone(si.link_row_for_term(wrapper, live(row(200, CHILD))), "起動時の会話でない中の子の行を書き手にした")
        got = si.link_row_for_term(wrapper, live(row(200, CHILD), row(300, S0)))
        self.assertEqual((got.pid, got.sid), (300, S0))
        self.assertIsNone(si.link_for_term(wrapper._replace(session=None), live(row(300, S0))), "起動時の会話が分からない端末を中の子で結んだ")
        self.assertEqual(si.link_for_term(view(100, owned=(100, 200)), live(row(100, S1), row(200, CHILD))), S1,
                         "端末の子の pid の完全一致の行は会話を問わない（/clear の後の初回も）")

    def test_linked_writer_is_kept_and_never_moves_to_another_child(self):
        """見直し 1 回目（high）: 包み（pid 100）の中の claude（200）と結んだ端末は、200 の行が一時的に消えた回に、同じ端末の中の
        別の会話（claude -p・201）へ付け替えない＝最後の結びを保つ。200 の行が戻れば（/clear も）200 の行で結ぶ。"""
        owned = (100, 200, 201)
        self.assertIsNone(si.link_for_term(view(100, owned=owned, writer=200), live(row(201, CHILD))),
                          "書き手の行が無い回に中のほかの子（claude -p）の会話へ付け替えた")
        self.assertIsNone(si.link_row_for_term(view(100, owned=owned, writer=200), live(row(201, CHILD))))
        self.assertEqual(si.link_for_term(view(100, owned=owned, writer=200), live(row(200, S1), row(201, CHILD))), S1)
        got = si.link_row_for_term(view(100, owned=owned, writer=200), live(row(201, CHILD), row(200, S2)))
        self.assertEqual((got.pid, got.sid), (200, S2), "書き手の /clear を追わない")
        self.assertIsNone(si.link_for_term(view(100, owned=(100, 201), writer=200), live(row(200, S2))),
                          "書き手が端末の中に居ない（pid の使い回し）のに結んだ")
        self.assertIsNone(si.link_for_term(view(100, owned=(), writer=200), live(row(200, S2))), "中の pid を読まなかった回に結んだ")

    def test_failed_or_misshapen_query_links_nothing(self):
        for why in ("disabled", "no_cli", "timeout", "exit", "too_big"):
            with self.subTest(why=why):
                self.assertIsNone(si.link_for_term(view(100), scb._live_failed(why, 1.0)))
        self.assertIsNone(si.link_for_term(view(100), scb.parse_live("not json")))
        self.assertIsNone(si.link_for_term(view(100), scb.parse_live("{}")))
        broken = live(row(100, S1), {"kind": "interactive", "pid": 7, "sessionId": "not-a-uuid", "startedAt": 1})
        self.assertFalse(broken.ok)
        self.assertIsNone(si.link_for_term(view(100), broken), "形の契約を破った行がある回は結ばない（表示は続くが結びは拒否）")
        self.assertIsNone(si.link_for_term(view(100), None))
        self.assertIsNone(si.link_for_term(view(100, alive=False), live(row(100, S1))), "子が生きていない端末は結ばない")
        self.assertIsNone(si.link_for_term(view(100), live(row(100, S1), row(100, S2))), "同じ pid の行が 2 本＝ちょうど 1 本でない")

    def test_shell_and_codex_terms_are_not_linked(self):
        self.assertIsNone(si.link_for_term(view(100, kind="shell", owned=(100, 200)), live(row(100, S1), row(200, S2))))
        self.assertIsNone(si.link_for_term(view(100, kind="codex"), live(row(100, S1))), "Codex は書き手の印（S2b-1）まで結ばない")

    def test_link_ignores_time_cwd_and_name(self):
        """I1: 行の時刻・cwd・名前を替えても結びは変わらない（pid と sid だけ）。"""
        base = si.link_for_term(view(100, owned=(100, 200)), live(row(100, S1), row(200, CHILD)))
        moved = live(row(100, S1, startedAt=1, cwd="/elsewhere", name="x"), row(200, CHILD, startedAt=5, cwd="/fixture/1"))
        self.assertEqual(si.link_for_term(view(100, owned=(100, 200)), moved), base)


class PtyCase(unittest.TestCase):
    def setUp(self):
        pty.close_all()
        self.addCleanup(pty.close_all)

    def open(self, argv=("/bin/sleep", "30"), kind="claude", session=S0, linked=True):
        term, why = pty.open_term(list(argv), env=ENV, kind=kind, session=session, linked=linked)
        self.assertIsNotNone(term, why)
        return term

    def public(self, term):
        return next(t for t in pty.list_public() if t["id"] == term.id)


class TermRelinkTest(PtyCase):
    def test_relink_writes_only_a_positive_observation_of_the_same_live_child(self):
        term = self.open()
        pid = term.proc.pid
        self.assertEqual((self.public(term)["linkState"], self.public(term)["identityAgeSec"]), ("unseen", None))
        self.assertFalse(pty.relink(term.id, pid + 100000, S1, time.monotonic(), pid), "別の pid の観測で書いた")
        for bad in (None, True, 0, "1"):
            self.assertFalse(pty.relink(term.id, pid, S1, time.monotonic(), bad), f"書き手の pid が {bad!r} の観測で書いた")
        self.assertEqual(term.session, S0)
        self.assertTrue(pty.relink(term.id, pid, S1, time.monotonic(), pid))
        self.assertEqual((term.session, self.public(term)["linkState"]), (S1, "ok"))
        self.assertIsInstance(self.public(term)["identityAgeSec"], int)
        self.assertFalse(pty.relink(term.id, pid, None, time.monotonic()))
        self.assertEqual((term.session, self.public(term)["linkState"]), (S1, "kept"), "sid の無い回に書き換えた")
        term.proc.kill()
        term.proc.wait(5)
        self.assertFalse(pty.relink(term.id, pid, S2, time.monotonic(), pid), "子が終わった後に書いた（挟み撃ちの後ろ側）")
        self.assertEqual(term.session, S1)

    def test_relink_remembers_the_writer_in_memory_only(self):
        """結んだ行の pid（書き手）は次の照会の控え（link_view）にだけ載る＝公開形には載らない。"""
        term = self.open()
        self.assertIsNone(term.link_view()["writer"], "まだ結んでいない端末に書き手がある")
        self.assertTrue(pty.relink(term.id, term.proc.pid, S1, time.monotonic(), NO_PID))
        self.assertEqual(term.link_view()["writer"], NO_PID)
        self.assertEqual([v["writer"] for v in pty.link_views() if v["id"] == term.id], [NO_PID])
        self.assertNotIn("writer", self.public(term))
        self.assertNotIn(NO_PID, self.public(term).values())

    def test_unlinked_terms_never_take_a_session(self):
        shell = self.open(argv=("/bin/sh",), kind="shell", session=None, linked=False)
        self.assertFalse(pty.relink(shell.id, shell.proc.pid, S1, time.monotonic(), shell.proc.pid))
        self.assertIsNone(shell.session)
        self.assertEqual((self.public(shell)["linkState"], self.public(shell)["identityAgeSec"]), ("none", None))

    def test_public_adds_only_link_state_and_age(self):
        """公開形は決めた鍵だけ・各値は決めた値（見直し 1 回目 low: pid の十進を JSON 全体から部分一致で探さない＝
        pid の数字が sid や端末 id に偶然含まれても落ちない・載っていれば鍵か値の食い違いで落ちる）。"""
        term = self.open()
        self.assertTrue(pty.relink(term.id, term.proc.pid, S1, time.monotonic(), term.proc.pid))
        pub = self.public(term)
        age = pub["identityAgeSec"]
        self.assertTrue(isinstance(age, int) and 0 <= age <= 5, age)
        self.assertEqual(pub, {"id": term.id, "kind": "claude", "session": S1, "projectId": None, "cols": term.cols,
                               "rows": term.rows, "alive": True, "exitCode": None, "startedAt": int(term.started_at),
                               "viewers": 0, "linkState": "ok", "identityAgeSec": age})
        self.assertIn(pub["linkState"], pty.LINK_STATES)

    def test_public_snapshots_the_link_under_one_lock(self):
        """見直し 1 回目（low）: public() が結びの状態を読んでロックを放した直後に relink が入っても、session・状態・観測の時刻の
        組は実在した 2 つのどちらか（「新しい sid・unseen・null」を返さない）。relink は public のロックを放した瞬間に差し込む。"""
        term = self.open()
        real, fired, me = term._lock, [], threading.get_ident()

        class Interleave:
            """public のロックを放した直後（同じスレッド・1 回だけ）に relink を差し込むロック。"""
            def __enter__(self):
                real.acquire()
                return self

            def __exit__(self, *exc):
                real.release()
                if not fired and threading.get_ident() == me:
                    fired.append(1)
                    term.relink(term.proc.pid, S1, 10.0, term.proc.pid)
                return False

        term._lock = Interleave()
        try:
            pub = term.public(12.0)
        finally:
            term._lock = real
        self.assertTrue(fired, "relink を差し込めなかった")
        self.assertEqual(term.session, S1)
        self.assertIn((pub["session"], pub["linkState"], pub["identityAgeSec"]), [(S0, "unseen", None), (S1, "ok", 2)],
                      "公開形が実在しなかった組（session と結びの状態が別の時点）を返した")

    def test_owned_pids_waits_for_ps_outside_the_input_lock(self):
        """見直し 1 回目（medium）: 中の pid の名簿（ps）を待つ間、同じ端末の打鍵・大きさの変更（_fdlock）を止めない。"""
        term = self.open()
        started, release, done = threading.Event(), threading.Event(), {}

        def slow_ps(tty):
            started.set()
            release.wait(3)                          # 守りを外した形（ps をロックの中で待つ）でも 3 秒で抜ける＝固まらずに赤
            return [NO_PID]

        with patch.object(pty, "_tty_pids", side_effect=slow_ps):
            worker = threading.Thread(target=lambda: done.setdefault("owned", term.owned_pids()), daemon=True)
            worker.start()
            try:
                self.assertTrue(started.wait(5), "ps を呼ばない")
                t0 = time.monotonic()
                resized = term.resize(81, 25)
                waited = time.monotonic() - t0
            finally:
                release.set()
                worker.join(10)
        self.assertTrue(resized)
        self.assertLess(waited, 1.0, f"ps を待つ間、大きさの変更が {waited:.2f} 秒止まった")
        self.assertEqual(done.get("owned"), frozenset([term.proc.pid, NO_PID]))

    def test_owned_pids_is_empty_when_the_child_ends_during_ps(self):
        """ps を待つ間に子が終わった＝その名簿は使わない（ロックの外で待つ代わりに、待った後に確かめ直す）。"""
        term = self.open()

        def ps_then_exit(tty):
            term.proc.kill()
            term.proc.wait(5)
            return [NO_PID]

        with patch.object(pty, "_tty_pids", side_effect=ps_then_exit):
            self.assertEqual(term.owned_pids(), frozenset(), "待つ間に子が終わったのに名簿を返した")

    def test_owned_pids_while_the_master_is_held(self):
        term = self.open(argv=("/bin/sh", "-c", "sleep 30 & echo CHILD=$!; wait"), kind="shell", session=None, linked=False)
        backlog, _s, _r, _p, viewer = term.subscribe()
        buf, child, end = bytearray(backlog), None, time.time() + 5
        while child is None and time.time() < end:
            m = re.search(rb"CHILD=(\d+)", buf)
            if m:
                child = int(m.group(1))
                break
            try:
                item = viewer.q.get(timeout=0.1)
            except Exception:  # noqa: BLE001 - queue.Empty
                continue
            if isinstance(item, (bytes, bytearray)):
                buf += item
        self.assertIsNotNone(child, bytes(buf)[-200:])
        owned = pty.owned_pids(term.id)
        self.assertIn(term.proc.pid, owned)
        self.assertIn(child, owned, "端末を制御端末に持つ子が入らない")
        term.close()
        self.assertEqual(pty.owned_pids(term.id), frozenset(), "閉じた端末の中の pid を返した（掟 8）")
        self.assertEqual(term.owned_pids(), frozenset())


class TermLinkOnceTest(PtyCase):
    """常駐の 1 回分（office_server.term_link_once）。一覧は read_live を差し替えた偽の行（本物の claude は起こさない）。"""

    def run_once(self, result):
        calls = []

        def fake(bin_, env, timeout=5.0, max_age=None, newer_than=None):
            calls.append({"bin": bin_, "env": env, "timeout": timeout, "max_age": max_age, "newer_than": newer_than})
            return result
        with patch.object(office.source_claude_bg, "read_live", side_effect=fake):
            wrote = office.term_link_once()
        return wrote, calls

    def test_no_claude_terms_means_no_query(self):
        """0 本なら照会 0 回（シェルの端末だけ・端末なし）。"""
        self.assertEqual(self.run_once(live()), (0, []))
        self.open(argv=("/bin/sh",), kind="shell", session=None, linked=False)
        self.assertEqual(self.run_once(live()), (0, []))

    def test_clear_follows_on_a_positive_observation(self):
        """N7・F3: /clear＝同じ pid のまま sid が替わる → 次の 1 回で端末の session が新しい会話へ（一覧 /api/term/list も）。"""
        term = self.open()
        with patch.dict(os.environ, {"OFFICE_CLAUDE_BIN": "/bin/echo"}):
            wrote, calls = self.run_once(live(row(term.proc.pid, S0)))
        self.assertEqual((wrote, term.session, self.public(term)["linkState"]), (1, S0, "ok"))
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0]["bin"], calls[0]["timeout"], calls[0]["max_age"], calls[0]["newer_than"]),
                         ("/bin/echo", office.TERM_LINK_TIMEOUT, None, None), "読み手は 1 本の read_live・新しい照会・上限 3 秒")
        self.assertLessEqual(set(calls[0]["env"]), {"PATH", "HOME", "LANG", "TERM"}, "子の環境が最小でない")
        wrote, _calls = self.run_once(live(row(term.proc.pid, S1), row(424242, S0)))
        self.assertEqual((wrote, term.session), (1, S1))
        self.assertEqual(self.public(term)["session"], S1)

    def test_failed_query_keeps_links(self):
        """R2-4: 照会の失敗・行なし・形違いでは何も書き換えない（結びは外れない・None から組み直さない）。"""
        term = self.open()
        self.run_once(live(row(term.proc.pid, S1)))
        self.assertEqual(term.session, S1)
        failures = [scb._live_failed(why, 2.0) for why in ("timeout", "exit", "not_json", "no_cli", "disabled")]
        failures += [live(row(term.proc.pid, S2), {"kind": "interactive", "pid": 9, "sessionId": "bad", "startedAt": 1}),
                     live(), live(row(777, S2))]
        for result in failures:
            with self.subTest(why=result.why or "no-row"):
                wrote, calls = self.run_once(result)
                self.assertEqual((wrote, len(calls)), (0, 1))
                self.assertEqual(term.session, S1, "照会の失敗で結びを書き換えた")
                self.assertEqual(self.public(term)["session"], S1)
                self.assertEqual(self.public(term)["linkState"], "kept")
        self.run_once(live(row(term.proc.pid, S2)))
        self.assertEqual((term.session, self.public(term)["linkState"]), (S2, "ok"), "失敗の後の正の観測で戻らない")

    def children(self, term, *names):
        """包みの sh が印字した子の pid（`echo NAME=$!`）を端末の出力から読む。"""
        backlog, _s, _r, _p, viewer = term.subscribe()
        buf, end, got = bytearray(backlog), time.time() + 5, {}
        while len(got) < len(names) and time.time() < end:
            for name in names:
                m = re.search(rb"%s=(\d+)" % name.encode("ascii"), buf)
                if m:
                    got[name] = int(m.group(1))
            if len(got) == len(names):
                break
            try:
                item = viewer.q.get(timeout=0.1)
            except Exception:  # noqa: BLE001 - queue.Empty
                continue
            if isinstance(item, (bytes, bytearray)):
                buf += item
        self.assertEqual(len(got), len(names), bytes(buf)[-200:])
        return [got[name] for name in names]

    def test_wrapped_claude_child_links_through_owned_pids(self):
        """端末の子が包み（ここでは sh）で claude がその子＝端末の中の pid（ps -t）で一意の行を結ぶ。pid の行を見た後は中の子で結ばない。"""
        term = self.open(argv=("/bin/sh", "-c", "sleep 30 & echo CHILD=$!; wait"))
        child, = self.children(term, "CHILD")
        wrote, _calls = self.run_once(live(row(child, S0)))
        self.assertEqual((wrote, term.session, term.link_view()["writer"]), (1, S0, child))
        self.run_once(live(row(term.proc.pid, S2), row(child, S1)))
        self.assertEqual(term.session, S2, "完全一致の行が先")
        wrote, _calls = self.run_once(live(row(child, S1)))
        self.assertEqual((wrote, term.session), (0, S2), "端末の pid の行を見た後に中の子の行で結んだ")

    def test_wrapped_writer_is_remembered_across_queries(self):
        """見直し 1 回目（high）: 包みの中の claude（A）と結んだ端末は、A の行が一時的に消えた照会で、同じ端末の中の別の会話
        （claude -p・B）へ移らない（書き手 A を覚える）。A の行が戻れば A の行で結ぶ（/clear も追う）。"""
        term = self.open(argv=("/bin/sh", "-c", "sleep 30 & echo A=$!; sleep 30 & echo B=$!; wait"))
        a, b = self.children(term, "A", "B")
        wrote, _calls = self.run_once(live(row(b, CHILD)))      # 見直し 2 回目: 起動時の会話の行がまだ無い初回は claude -p を書き手にしない
        self.assertEqual((wrote, term.session, self.public(term)["linkState"], term.link_view()["writer"]), (0, S0, "unseen", None),
                         "初回の結びで、起動時の会話でない中の子（claude -p）を書き手にした")
        wrote, _calls = self.run_once(live(row(b, CHILD), row(a, S0)))
        self.assertEqual((wrote, term.session, term.link_view()["writer"]), (1, S0, a))
        wrote, _calls = self.run_once(live(row(b, CHILD)))
        self.assertEqual((wrote, term.session, self.public(term)["linkState"]), (0, S0, "kept"),
                         "書き手の行が消えた回に、端末の中の別の会話（claude -p）へ付け替えた")
        wrote, _calls = self.run_once(live(row(b, CHILD), row(a, S2)))
        self.assertEqual((wrote, term.session, term.link_view()["writer"]), (1, S2, a), "書き手の /clear を追わない")

    def test_term_list_api_carries_link_state_and_no_pid(self):
        term = self.open()
        self.run_once(live(row(term.proc.pid, S1)))
        h = office.Handler.__new__(office.Handler)
        import io
        h.path, h.command, h.request_version = "/api/term/list", "GET", "HTTP/1.1"
        h.requestline, h.client_address = "GET /api/term/list HTTP/1.1", ("127.0.0.1", 50000)
        h.headers = {"Host": "127.0.0.1:4780", "X-Office-Local": "1"}
        h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
        h.do_GET()
        raw = h.wfile.getvalue()
        self.assertIn(b" 200 ", raw.split(b"\r\n", 1)[0])
        body = json.loads(raw.partition(b"\r\n\r\n")[2])
        got = next(t for t in body["terms"] if t["id"] == term.id)
        self.assertEqual((got["session"], got["linkState"]), (S1, "ok"))
        self.assertIsInstance(got["identityAgeSec"], int)
        self.assertEqual(set(got), {"id", "kind", "session", "projectId", "cols", "rows", "alive", "exitCode", "startedAt",
                                    "viewers", "linkState", "identityAgeSec"}, "一覧の行の鍵が決めた物と違う（pid・argv・cwd を載せない）")
        self.assertNotIn("pid", json.dumps(body))
        self.assertNotIn("/bin/sleep", json.dumps(body))

    def test_link_state_never_reaches_office_json(self):
        """I8: 結びの状態は端末のメモリとローカルの API だけ（office_json＝中継へ行く元に載らない）。"""
        term = self.open()
        self.run_once(live(row(term.proc.pid, S1)))
        with patch.dict(os.environ, {"OFFICE_AGENTS_CLI": "0", "OFFICE_SOURCES_CODEX": "0"}):
            data = json.dumps(office.office_json(), ensure_ascii=False)
        for word in ("linkState", "identityAgeSec", term.id):
            self.assertNotIn(word, data)


if __name__ == "__main__":
    unittest.main()
