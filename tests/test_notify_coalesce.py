#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R142-S1-0: Mac で出した許可の通知（正本= ~/.claude/plans/r142-gap.md S1-0 ①a・①b）。

①a（この段）: POST /api/approval/reply の許可の通知を、返事の後ろ（裏の 1 本のスレッド）へ移した。
  - 偽の通知（OFFICE_FAKE_NOTIFY）に 300 ms の遅れを入れても、返事は通知を待たない（中央値 100 ms 以内・1 件も 300 ms に届かない）
  - 許可 1 件ごとに通知の行が 1 行出る（受けた順＝行の並びまで照合・拒否では出ない）
  - 行き先は呼んだスレッドの環境で決める（裏で読み直さない＝テストが環境を戻した後に本物の通知を鳴らさない）
  - 裏のスレッドを起こせないときは今までどおり返事の前に出す（通知を落とさない）
  - 別モデルの見直し（2026-11-20）: 待ち行列は NOTIFY_QUEUE_MAX 件まで（満杯なら返事の側で NOTIFY_PUT_WAIT 秒まで空きを待って順を保ち、
    空かなければその場で出す）・本文に渡せない字（NUL・サロゲート）があっても固定の文で 1 件出す
  - 見直し 2 回目: 渡せない字は渡す前にいつも落とす（サロゲートの全域・偽の通知も本物も同じ）・osascript が 0 以外で終わったら固定の文で
    もう 1 回だけ出す・満杯で待つ要求どうしは受けた順（後から来た要求が先に空きを取らない）・待ちの合計は自分の NOTIFY_PUT_WAIT まで・
    テストで入れ替えた裏のスレッドは終わりの合図（None）で止めて join してから元へ戻す
  ＝①a の決まり（1 件 1 行・音つき）は ⚙「許可の通知のまとめ」を毎回にした設定（approvalNotifyBatch:false）で確かめる（NotifyAfterReplyTest）。
①b（CoalesceTest・既定のまとめる設定）: 同じ窓（NOTIFY_BATCH_SEC＝60 秒・試験は縮める）の許可は「最初の 1 件をすぐ」＋「終わりに ほか N 件 の 1 通」
  ＝連続 5 件で 2 行・どの許可もどちらかに数える（落とさない）。まとめるのは段が remote・review の許可だけ＝危ない段（mac）・判定できなかった段
  （unjudged）・段の無い掲示は窓に入れず 1 件ずつ・すぐ・音つき。音はそれらと、入口の印（via）の無い許可だけ（偽の通知の行は音なしだけ末尾に「<TAB>quiet」）。スマホからの許可（src="remote"・_approve_remote の notify）は 1 件ごと・音つき・
  待たない。⚙ を毎回に戻すと 1 件ごと・音つき。窓のタイマーを起こせなければ 1 件ごとに出す。

本物の HTTP（127.0.0.1 の空いているポート）で回す・一時 HOME・本番の 4780 と本物の ~/.claude には触らない。本物の通知（osascript）は呼ばない。
"""
import http.client
import importlib.util
import json
import os
import pathlib
import statistics
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "server" / "office_server.py"
SLOW = 0.3          # 偽の通知の所要（osascript の起動と表示の代わり）
QUICK = 0.1         # 返事の上限（計画書 S1-0 の完了条件 2）
FIXED = "（通知の本文に表示できない字がありました。Mac の画面で確かめてください）"
BAD = ("Bash: a\x00b", "Bash: \ud800", "Bash: \udc80", "Bash: \udcff", "Bash: \udfff")   # NUL とサロゲートの全域（両端と生のバイトの範囲）


def unpassable(text):
    return any(c == "\x00" or 0xD800 <= ord(c) <= 0xDFFF for c in text)


def osascript_like(calls, codes=None):
    """本物の subprocess.run と osascript の振る舞いの写し（本物の通知は鳴らさない）: NUL と U+DC80〜U+DCFF 以外のサロゲートは ValueError、
    U+DC80〜U+DCFF は ValueError を出さずに生のバイトで渡り osascript が終了 1（Python 3.9 と 3.14 で実測）。codes を渡すとその順の終了コード。
    20 回を超えて呼ばれたら止める（繰り返しの変異でテストが止まらないように）。"""
    def run(argv, *a, **k):
        script = argv[2]
        if "\x00" in script:
            raise ValueError("embedded null byte")
        if any(0xD800 <= ord(c) <= 0xDFFF and not 0xDC80 <= ord(c) <= 0xDCFF for c in script):
            raise UnicodeEncodeError("utf-8", script, 0, 1, "surrogates not allowed")
        calls.append(argv)
        if len(calls) > 20:
            raise AssertionError("osascript を繰り返し呼んでいる")
        if codes:
            return subprocess.CompletedProcess(argv, codes.pop(0))
        return subprocess.CompletedProcess(argv, 1 if any(0xDC80 <= ord(c) <= 0xDCFF for c in script) else 0)
    return run


class NotifyAfterReplyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="notify_after_")
        cls.addClassCleanup(tmp.cleanup)
        cls.home = pathlib.Path(tmp.name)
        (cls.home / ".claude" / "office_approvals").mkdir(parents=True)
        # ①a の決まり（許可 1 件ごとに 1 行・音つき）は ⚙「許可の通知のまとめ」を毎回にして確かめる（①b のまとめは CoalesceTest）
        (cls.home / "office_config.json").write_text('{"projects": {}, "approvalNotifyBatch": false}\n', encoding="utf-8")
        cls.notify = cls.home / "notify.log"
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(cls.home), "OFFICE_DATA": str(cls.home),
            "OFFICE_CONFIG": str(cls.home / "office_config.json"), "OFFICE_LANG": "ja",
            "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_FAKE_NOTIFY": str(cls.notify)})
        env.start()
        cls.addClassCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("office_server_notify_t", SRC)
        cls.office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.office)
        # 偽の通知に遅れを挟む（裏のスレッドもモジュールの名前で引く＝ここで差し替えた物を使う）。gate に Event を置くと、それが立つまで出さない
        cls.delay = [0.0]
        cls.gate = [None]
        real = cls.office._notify_send

        def slow(*a, **k):
            if cls.gate[0] is not None:
                cls.gate[0].wait(10)
            if cls.delay[0]:
                time.sleep(cls.delay[0])
            return real(*a, **k)

        cls.office._notify_send = slow
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.office.Handler)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.addClassCleanup(lambda: cls.stop_worker(cls.office._NOTIFY))   # このクラスが読み込んだ版の裏のスレッドも止める
        cls.addClassCleanup(cls.wait_quiet)                # 一時 HOME を消す前に裏の通知を出し切る（後に積んだ物から先に回る）
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]
        cls.seq = 0

    def setUp(self):
        self.delay[0] = 0.0
        self.gate[0] = None
        self.wait_quiet()
        if self.notify.exists():
            self.notify.unlink()

    @classmethod
    def wait_quiet(cls, timeout=10.0):
        """裏の通知が出切るまで待つ（待ち行列が空になる）。"""
        end = time.time() + timeout
        while time.time() < end and cls.office._notify_pending():
            time.sleep(0.02)

    @staticmethod
    def stop_worker(slot):
        """裏のスレッドに終わりの合図（None）を渡して join する（q.get() で待ちっぱなしのスレッドを残さない）。止まらなければ赤。"""
        th, q = slot.get("thread"), slot.get("queue")
        if th is None or q is None or not th.is_alive():
            return
        q.put(None, timeout=5)
        th.join(5)
        if th.is_alive():
            raise AssertionError("通知の裏のスレッドが終わりの合図で止まらない")

    def fresh_worker(self, size, wait):
        """待ち行列の上限と待ちの秒を変えた新しい裏のスレッドで回す（終わったら、入れ替えたスレッドに終わりの合図を渡して join し、
        元の値と元のスレッドに戻す＝テストのたびに待ちっぱなしのスレッドを増やさない）。"""
        o = self.office
        saved = (o.NOTIFY_QUEUE_MAX, o.NOTIFY_PUT_WAIT, dict(o._NOTIFY))
        o.NOTIFY_QUEUE_MAX, o.NOTIFY_PUT_WAIT = size, wait
        o._NOTIFY.update(thread=None, queue=None)

        def restore():
            self.wait_quiet()
            self.stop_worker(o._NOTIFY)
            o.NOTIFY_QUEUE_MAX, o.NOTIFY_PUT_WAIT = saved[0], saved[1]
            o._NOTIFY.update(saved[2])
        self.addCleanup(restore)

    def hold_worker(self):
        """裏（と、その場で出す道）を止める門。テストの終わりに必ず開ける（後始末の順＝fresh_worker の restore より先）。"""
        gate = threading.Event()
        self.gate[0] = gate
        self.addCleanup(gate.set)
        return gate

    def lines(self):
        return self.notify.read_text(encoding="utf-8").splitlines() if self.notify.exists() else []

    def wait_lines(self, n, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end and len(self.lines()) < n:
            time.sleep(0.02)
        return self.lines()

    def asked(self, title):
        """偽の掲示 1 件（hook と同じ名前と形・心拍は今）。→ (session, askId)"""
        type(self).seq += 1
        sid, aid = f"sess-notify{self.seq:04d}", "%032x" % (0xA000 + self.seq)
        rec = {"session": sid, "askId": aid, "tool": "Bash", "kind": "permission", "title": title, "options": [],
               "cwd": "/tmp", "ts": time.time(), "deadline": time.time() + 600, "pid": 1}
        (self.home / ".claude" / "office_approvals" / f"{sid}.{aid}.json").write_text(json.dumps(rec), encoding="utf-8")
        return sid, aid

    def reply(self, sid, aid, behavior="allow", message=""):
        """本物の HTTP で答える（画面と同じ見出し）。→ (HTTP の番号, 所要の秒)"""
        raw = json.dumps({"session": sid, "behavior": behavior, "askId": aid, "message": message}).encode()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        t0 = time.perf_counter()
        c.request("POST", "/api/approval/reply", body=raw, headers={
            "Host": f"127.0.0.1:{self.port}", "X-Office-Local": "1", "Origin": "http://127.0.0.1:4780",
            "Content-Type": "application/json", "Content-Length": str(len(raw))})
        r = c.getresponse()
        r.read()
        took = time.perf_counter() - t0
        c.close()
        return r.status, took

    def test_reply_does_not_wait_for_the_notification(self):
        """偽の通知に 300 ms の遅れ: 返事は通知を待たない・返った時点でその許可の行はまだ無い・後から 1 件 1 行ずつ出る。"""
        sid, aid = self.asked("温める")
        self.assertEqual(self.reply(sid, aid, "deny", "温める")[0], 200)       # 初回の読み込みを数えない
        self.delay[0] = SLOW
        took, titles = [], [f"npm test {i}" for i in range(5)]
        for title in titles:
            sid, aid = self.asked(title)
            code, t = self.reply(sid, aid)
            self.assertEqual(code, 200)
            self.assertFalse(any(title in ln for ln in self.lines()), f"返事より先に通知を出した: {title}")
            took.append(t)
        self.assertLess(statistics.median(took), QUICK, f"返事が通知を待っている: {[round(x * 1000) for x in took]} ms")
        self.assertLess(max(took), SLOW, f"返事が通知を待った回がある: {[round(x * 1000) for x in took]} ms")
        self.wait_lines(len(titles))
        self.wait_quiet()
        self.assertEqual(self.lines(), [f"✅ Mac で許可\tBash: {t}" for t in titles], "1 件 1 行・受けた順ではない")

    def test_deny_does_not_notify(self):
        """拒否（言葉の答え）は今までどおり通知しない。"""
        sid, aid = self.asked("拒否する操作")
        self.assertEqual(self.reply(sid, aid, "deny", "B 案で")[0], 200)
        sid, aid = self.asked("許可する操作")
        self.assertEqual(self.reply(sid, aid)[0], 200)
        got = self.wait_lines(1)
        time.sleep(0.2)
        self.assertEqual(len(self.lines()), 1, got)
        self.assertIn("許可する操作", got[0])

    def test_destination_is_decided_when_queued(self):
        """行き先は返事の側で決めて渡す: 待ち行列で待っている間に OFFICE_FAKE_NOTIFY が消えても、偽の通知のファイルへ書き、
        osascript は呼ばない（1 件目の遅れの間に 2 件目が待ち行列に居る＝裏が 2 件目を出すのは環境が変わった後）。"""
        self.delay[0] = SLOW
        calls = []
        real_run = self.office.subprocess.run

        def spy(argv, *a, **k):
            if argv and argv[0] == "osascript":
                calls.append(argv)
                return subprocess.CompletedProcess(argv, 0)
            return real_run(argv, *a, **k)

        first, second = self.asked("行き先 1 件目"), self.asked("行き先 2 件目")
        with mock.patch.object(self.office.subprocess, "run", spy):
            self.assertEqual(self.reply(*first)[0], 200)
            self.assertEqual(self.reply(*second)[0], 200)
            with mock.patch.dict(os.environ):
                os.environ.pop("OFFICE_FAKE_NOTIFY", None)
                self.wait_quiet()
        self.assertEqual(calls, [], "環境が変わった後に本物の通知（osascript）を呼んだ")
        got = self.lines()
        self.assertEqual([sum(t in ln for ln in got) for t in ("行き先 1 件目", "行き先 2 件目")], [1, 1], got)

    def test_without_a_thread_it_still_notifies(self):
        """裏のスレッドを起こせない（RuntimeError）ときは、今までどおりその場で出す（通知を落とさない）。"""
        class NoThread:
            def __init__(self, *a, **k):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")

        self.fresh_worker(self.office.NOTIFY_QUEUE_MAX, self.office.NOTIFY_PUT_WAIT)
        with mock.patch.object(self.office.threading, "Thread", NoThread):
            self.office._notify_security_later("✅ Mac で許可", "Bash: その場で")
        self.assertEqual(self.lines(), ["✅ Mac で許可\tBash: その場で"])

    # ── 別モデルの見直し（2026-11-20）──────────────────────────────────────────────
    def test_queue_has_a_bound_and_never_drops(self):
        """high: 待ち行列は上限まで。満杯で空かなければ、返事の側で NOTIFY_PUT_WAIT 秒だけ待ってからその場で出す（落とさない）。
        裏が 1 件 1 秒かかる・上限 2・待ち 0.3 秒: 1 件目は裏が持ち、2・3 件目は待ち行列、4 件目は 0.3 秒待って空かない＝その場で出す。"""
        self.fresh_worker(2, 0.3)
        self.delay[0] = 1.0
        took = []
        for i in range(4):
            t0 = time.perf_counter()
            self.office._notify_security_later("✅ Mac で許可", f"Bash: 上限 {i}")
            took.append(time.perf_counter() - t0)
        self.assertLess(max(took[:3]), 0.25, f"空きのある間は待たない: {took}")
        self.assertGreaterEqual(took[3], 0.3, f"満杯なのに空きを待たずに積んだ（上限が効いていない）: {took}")
        self.wait_lines(4)
        self.wait_quiet()
        got = self.lines()
        self.assertEqual(sorted(got), sorted(f"✅ Mac で許可\tBash: 上限 {i}" for i in range(4)), "落とした・二重に出した")
        self.assertEqual(got[1], "✅ Mac で許可\tBash: 上限 3", "空かなかった 1 件はその場で出る（待ち行列の 2 件より先）")

    def test_full_queue_waits_for_room_and_keeps_the_order(self):
        """high: 満杯でも、待ちの間に裏が 1 件出して空けば、その 1 件は待ち行列に入る＝受けた順のまま。"""
        self.fresh_worker(2, 2.0)
        self.delay[0] = 0.4
        took = []
        for i in range(4):
            t0 = time.perf_counter()
            self.office._notify_security_later("✅ Mac で許可", f"Bash: 順 {i}")
            took.append(time.perf_counter() - t0)
        self.assertTrue(0.2 <= took[3] < 1.5, f"空きを待って積んでいない: {took}")
        self.wait_lines(4)
        self.wait_quiet()
        self.assertEqual(self.lines(), [f"✅ Mac で許可\tBash: 順 {i}" for i in range(4)])

    def test_unpassable_text_still_notifies_with_a_fixed_text(self):
        """medium: 本文に通知へ渡せない字（NUL・サロゲートの全域 U+D800〜U+DFFF）があれば、渡す前に見つけて、黙って落とさずに
        題は渡せる字だけ・本文は固定の文で 1 件出す。偽の通知も本物も同じ扱い。見直し 2 回目: U+DC80〜U+DCFF は subprocess が
        ValueError を出さずに生のバイトで渡し osascript が終了 1 で黙って終わる＝例外を待たずに、渡す前にいつも落とす。"""
        sid, aid = self.asked("rm -rf build\x00; echo")                         # 掲示の題に NUL（short() は落とさない）
        self.assertEqual(self.reply(sid, aid)[0], 200)
        self.wait_lines(1)
        self.wait_quiet()
        self.assertEqual(self.lines(), [f"✅ Mac で許可\t{FIXED}"])
        for body in BAD:                                                        # 偽の通知のファイル（題の渡せない字は落とす）
            self.office._notify_send(self.notify, "✅ Mac\udc80 で許可", body)
        self.office._notify_send(self.notify, "✅ Mac\x00 で許可", "Bash: 題だけ")
        self.assertEqual(self.lines()[1:], [f"✅ Mac で許可\t{FIXED}"] * len(BAD) + ["✅ Mac で許可\tBash: 題だけ"])
        calls = []
        with mock.patch.object(self.office.subprocess, "run", osascript_like(calls)):
            for body in BAD:
                self.office._notify_send(None, "✅ Mac\udc80 で許可", body)
            self.office._notify_send(None, "✅ Mac\x00 で許可", "Bash: 題だけ")
        self.assertEqual(len(calls), len(BAD) + 1, "1 件に 1 回ずつ（落とした・繰り返した）")
        self.assertFalse([c for c in calls if unpassable(c[2])], "渡せない字を osascript へ渡した")
        for argv in calls[:-1]:
            self.assertIn('with title "✅ Mac で許可"', argv[2])
            self.assertIn(FIXED, argv[2])
        self.assertIn('display notification "Bash: 題だけ" with title "✅ Mac で許可"', calls[-1][2])

    def test_failed_osascript_sends_the_fixed_text_once(self):
        """medium（見直し 2 回目）: osascript が 0 以外で終わったら、固定の文の通知をもう 1 回だけ出す（黙って落とさない・繰り返さない）。
        見直し 3 回目: 本文に渡せない字があって最初から固定の文で送った時も、0 以外なら 1 回だけ出し直す（最大 2 回は同じ）。"""
        for body in ("Bash: npm test", "Bash: a\x00b"):
            first = '"Bash: npm test"' if body == "Bash: npm test" else FIXED
            for codes, want in (([0], 1), ([1, 0], 2), ([1, 1], 2), ([2, 1], 2)):
                with self.subTest(body=body, codes=codes):
                    calls = []
                    with mock.patch.object(self.office.subprocess, "run", osascript_like(calls, list(codes))):
                        self.office._notify_send(None, "✅ Mac で許可", body)
                    self.assertEqual(len(calls), want, [c[2] for c in calls])
                    self.assertIn(first, calls[0][2])
                    if want == 2:
                        self.assertIn(FIXED, calls[1][2])
                        self.assertIn('with title "✅ Mac で許可"', calls[1][2])

    def test_waiting_senders_keep_their_order_when_room_appears(self):
        """medium（見直し 2 回目）: 満杯で待っている要求どうしは受けた順＝空きができた瞬間に後から来た要求が、先に待っていた要求より
        先に空きを取らない（待ち行列へ入れる所を直列にした）。並行する送り元: 裏が 1 件目で止まり・待ち行列（上限 1）が満杯の間に
        A1〜A3 が順に待つ → 待っている人へ知らせないまま空きを 1 つ足す（裏が 1 件取った直後・待っている人が起きる前と同じ窓）→
        B1・B2 が来る。直す前は B1 がその空きを取って A1〜A3 を追い越した。"""
        self.fresh_worker(1, 10.0)
        gate = self.hold_worker()
        send = lambda name: self.office._notify_security_later("✅ Mac で許可", f"Bash: {name}")   # noqa: E731
        send("0")
        q = self.office._NOTIFY["queue"]
        end = time.time() + 5
        while q.qsize() and time.time() < end:                                 # 裏が 0 を取って門で止まる
            time.sleep(0.01)
        send("1")                                                               # 待ち行列が満杯（上限 1）
        senders = []
        for k, name in enumerate(("A1", "A2", "A3", "B1", "B2"), 1):
            if name == "B1":
                with q.mutex:
                    q.maxsize += 1                                              # 空きが 1 つ（待っている A にはまだ知らせない）
            th = threading.Thread(target=send, args=(name,), daemon=True)
            th.start()
            senders.append(th)
            end = time.time() + 1                                               # 順番待ちの列に並ぶまで（重い機械でも並ぶ順を決める。
            while len(self.office._NOTIFY_WAITERS) < k and time.time() < end:   # 列を使わない版は 1 秒で先へ）
                time.sleep(0.01)
            if name.startswith("A"):
                self.assertTrue(th.is_alive(), f"{name} が待っていない（満杯になっていない）")
        gate.set()
        for th in senders:
            th.join(10)
        self.wait_lines(7)
        self.wait_quiet()
        self.assertEqual(self.lines(), [f"✅ Mac で許可\tBash: {n}" for n in ("0", "1", "A1", "A2", "A3", "B1", "B2")],
                         "後から来た要求が、先に待っていた要求を追い越した")

    def test_waiting_in_line_never_exceeds_the_wait(self):
        """medium（見直し 2 回目）: 順番待ちの列の後ろにいても、待ちの合計は自分の NOTIFY_PUT_WAIT まで（前の人の待ちを足さない）＝
        超えたらその場で出す側（False）へ返る。空かない満杯の待ち行列に 0.1 秒ずらして 3 本が並ぶ（待ちは 0.5 秒・ロックを握ったまま
        待つ形なら 2 本目は 0.9 秒・3 本目は 1.3 秒になる）。"""
        q = self.office.queue.Queue(maxsize=1)
        q.put_nowait(("詰まっている 1 件",))
        got, threads = {}, []

        def wait_in_line(i):
            t0 = time.perf_counter()
            ok = self.office._notify_enqueue(q, ("待つ", i), 0.5)
            got[i] = (ok, round(time.perf_counter() - t0, 3))

        for i in range(3):
            th = threading.Thread(target=wait_in_line, args=(i,), daemon=True)
            th.start()
            threads.append(th)
            time.sleep(0.1)
        for th in threads:
            th.join(5)
        self.assertEqual([got[i][0] for i in range(3)], [False] * 3, got)
        self.assertTrue(all(0.48 <= got[i][1] < 0.75 for i in range(3)), f"待ちの合計が上限を超えた・待たなかった: {got}")
        self.assertEqual(q.qsize(), 1)
        self.assertEqual(len(self.office._NOTIFY_WAITERS), 0, "順番待ちの列に残った")

    def test_swapped_worker_is_stopped_and_joined(self):
        """low（見直し 2 回目）: fresh_worker で入れ替えた裏のスレッドは、後始末で終わりの合図（None）を受けて止まり、join してから
        元の組へ戻る（テストのたびに q.get() で待ちっぱなしのスレッドを増やさない）。"""
        saved = dict(self.office._NOTIFY)
        self.fresh_worker(2, 0.3)
        self.office._notify_security_later("✅ Mac で許可", "Bash: 入れ替え")
        th = self.office._NOTIFY["thread"]
        self.assertIsNot(th, saved["thread"])
        self.assertTrue(th.is_alive())
        self.doCleanups()                                                       # fresh_worker の後始末をここで回す
        self.assertFalse(th.is_alive(), "入れ替えたスレッドが止まっていない")
        self.assertEqual(self.office._NOTIFY, saved, "元の組へ戻っていない")
        self.assertEqual(self.lines(), ["✅ Mac で許可\tBash: 入れ替え"])


QUIET = "\tquiet"   # 偽の通知の行の末尾（音なしの通知だけ）
WINDOW = 2.0        # まとめの窓（本番は 60 秒・試験は縮める。窓の中の数件の HTTP が重い機械でも収まる長さ）


class CoalesceTest(unittest.TestCase):
    """R142-S1-0 ①b: Mac で出した許可の通知のまとめ（既定）と音の絞り込み・スマホの許可は 1 件ごと・⚙ で毎回に戻す。"""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="notify_coalesce_")
        cls.addClassCleanup(tmp.cleanup)
        cls.home = pathlib.Path(tmp.name)
        (cls.home / ".claude" / "office_approvals").mkdir(parents=True)
        (cls.home / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")   # まとめる（既定）
        cls.notify = cls.home / "notify.log"
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(cls.home), "OFFICE_DATA": str(cls.home),
            "OFFICE_CONFIG": str(cls.home / "office_config.json"), "OFFICE_LANG": "ja",
            "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_FAKE_NOTIFY": str(cls.notify)})
        env.start()
        cls.addClassCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("office_server_coalesce_t", SRC)
        cls.office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.office)
        cls.office.NOTIFY_BATCH_SEC = WINDOW
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.office.Handler)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.addClassCleanup(lambda: NotifyAfterReplyTest.stop_worker(cls.office._NOTIFY))
        cls.addClassCleanup(cls.settle)                        # 窓を閉じて裏の通知を出し切ってから一時 HOME を消す
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]
        cls.seq = 0

    @classmethod
    def settle(cls, timeout=10.0):
        """開いている窓を閉じて（数えた分を出す）、裏の待ち行列が空になるまで待つ。"""
        cls.office._approval_batch_stop()
        end = time.time() + timeout
        while time.time() < end and cls.office._notify_pending():
            time.sleep(0.02)

    def setUp(self):
        self.settle()
        if self.notify.exists():
            self.notify.unlink()

    def lines(self):
        return self.notify.read_text(encoding="utf-8").splitlines() if self.notify.exists() else []

    def wait_window(self, timeout=15.0):
        """窓が自分で閉じる（タイマー）まで待ち、裏の通知を出し切る（_approval_batch_stop は使わない＝本物の閉じ方を見る）。"""
        end = time.time() + timeout
        while time.time() < end and (self.office._BATCH["win"] is not None or self.office._notify_pending()):
            time.sleep(0.02)
        time.sleep(0.05)
        end = time.time() + timeout
        while time.time() < end and self.office._notify_pending():
            time.sleep(0.02)
        return self.lines()

    def flush(self):
        """窓を今閉じて（数えた分を出す）、裏の通知を出し切る。"""
        self.settle()
        return self.lines()

    def asked(self, title, level="remote", reasons=(), canon=True):
        """偽の掲示 1 件（hook と同じ名前と形・段は掲示の level・reasons・全文の有無で決まる）。→ (session, askId)"""
        type(self).seq += 1
        sid, aid = f"sess-batch{self.seq:04d}", "%032x" % (0xB000 + self.seq)
        rec = {"session": sid, "askId": aid, "tool": "Bash", "kind": "permission", "title": title, "options": [],
               "cwd": "/tmp", "ts": time.time(), "deadline": time.time() + 600, "pid": 1}
        if level is not None:
            rec.update(level=level, reasons=list(reasons))
        if canon:
            rec["inputCanon"] = json.dumps({"tool": "Bash", "input": {"command": title}})
        (self.home / ".claude" / "office_approvals" / f"{sid}.{aid}.json").write_text(json.dumps(rec), encoding="utf-8")
        return sid, aid

    def request(self, method, path, body=None, origin=True):
        raw = b"" if body is None else json.dumps(body).encode()
        headers = {"Host": f"127.0.0.1:{self.port}", "X-Office-Local": "1", "Content-Type": "application/json",
                   "Content-Length": str(len(raw))}
        if origin:
            headers["Origin"] = "http://127.0.0.1:4780"
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=raw if body is not None else None, headers=headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if data else None)

    def allow(self, title, via="app-key", **kw):
        sid, aid = self.asked(title, **kw)
        body = {"session": sid, "behavior": "allow", "askId": aid, "message": ""}
        if via is not None:
            body["via"] = via
        code, out = self.request("POST", "/api/approval/reply", body)
        self.assertEqual(code, 200, out)

    def test_five_mac_approvals_make_at_most_two_lines(self):
        """連続 5 件の許可（Mac で出した分）: 最初の 1 件はすぐ 1 行・残りの 4 件は窓の終わりに「ほか 4 件」の 1 行＝2 行・5 件とも数える。"""
        for i in range(5):
            self.allow(f"npm test {i}")
        got = self.wait_window()
        self.assertLessEqual(len(got), 2, got)
        self.assertEqual(got, [f"✅ Mac で許可\tBash: npm test 0{QUIET}", f"✅ Mac で許可 ほか4件\tBash 4{QUIET}"],
                         "まとめの 2 行の形・数（最初の 1 件＋ほか 4 件＝5 件）が違う")
        self.allow("npm test 5")                                                 # 窓が閉じた後の次の許可はまたすぐ出る
        self.assertEqual(self.wait_window()[2:], [f"✅ Mac で許可\tBash: npm test 5{QUIET}"])

    def test_sound_only_for_risky_unknown_or_unmarked(self):
        """音は mac の段・判定できなかった段・段の無い掲示・入口の印（許可表の via）の無い許可だけ（1 件ずつ・窓をまたいで）。"""
        cases = (  # (説明, 掲示の段, 理由, 全文, via, 音)
            ("remote＋キー", "remote", (), True, "app-key", False),
            ("review＋クリック", "review", (), True, "app-click", False),
            ("remote＋2 回押し", "remote", (), True, "app-armed", False),
            ("危ない段（mac・削除）", "mac", ("delete",), True, "app-key", True),
            ("判定できない（理由）", "mac", ("syntax",), True, "app-key", True),
            ("判定できない（全文なし）", "remote", (), False, "app-key", True),
            ("段の無い掲示（旧 hook）", None, (), True, "app-key", True),
            ("入口の印なし", "remote", (), True, None, True),
            ("表に無い印", "remote", (), True, "app-evil", True),
            ("大小違いの印", "remote", (), True, "APP-KEY", True),
        )
        for label, level, reasons, canon, via, loud in cases:
            with self.subTest(label):
                before = len(self.lines())
                self.allow(label, via=via, level=level, reasons=reasons, canon=canon)
                got = self.flush()[before:]
                self.assertEqual(got, [f"✅ Mac で許可\tBash: {label}" + ("" if loud else QUIET)], label)

    def drained(self, timeout=10.0):
        """窓は閉じずに、裏の待ち行列だけ出し切る（窓の終わりを待たずに出ている行を見る）。"""
        end = time.time() + timeout
        while time.time() < end and self.office._notify_pending():
            time.sleep(0.02)
        return self.lines()

    def test_risky_or_unknown_approvals_are_never_batched(self):
        """危ない段・判定できなかった段・段の無い掲示の許可はまとめない（R142-S1-A2＝数字 1 つで通せる後の手当て）:
        窓が開いていても 1 件ずつ・すぐ・音つき・掲示の題つき。終わりの 1 通に数えるのはふつうの許可だけ。"""
        self.allow("ふつう 1")                                                   # 窓を開く（すぐ・音なし）
        self.allow("危ない", level="mac", reasons=("delete",))
        self.allow("読めない", level="remote", canon=False)
        self.allow("段なし", level=None)
        self.assertIsNotNone(self.office._BATCH["win"], "窓が開いていない（この試験は窓の中で見る）")
        self.assertEqual(self.drained(), [f"✅ Mac で許可\tBash: ふつう 1{QUIET}", "✅ Mac で許可\tBash: 危ない",
                                          "✅ Mac で許可\tBash: 読めない", "✅ Mac で許可\tBash: 段なし"],
                         "危ない段・判定できなかった段・段の無い掲示の許可を窓の終わりまで待たせた・束に入れた・音を消した")
        self.allow("ふつう 2")
        self.assertEqual(self.flush()[4:], [f"✅ Mac で許可 ほか1件\tBash 1{QUIET}"], "まとめの数に危ない段の許可を入れた")
        self.allow("危ない（窓なし）", level="mac", reasons=("delete",))          # 窓が無くても窓を開かない（次のふつうの許可が最初の 1 件）
        self.assertIsNone(self.office._BATCH["win"], "危ない段の許可で窓を開いた")
        self.allow("ふつう 3")
        self.assertEqual(self.flush()[5:], ["✅ Mac で許可\tBash: 危ない（窓なし）", f"✅ Mac で許可\tBash: ふつう 3{QUIET}"])

    def test_summary_rings_when_a_counted_approval_is_loud(self):
        """窓の 2 件目からに音つきの許可（入口の印の無いふつうの許可）が 1 件でもあれば終わりの 1 通は鳴る・無ければ無音。"""
        self.allow("ふつう 1")
        self.allow("印なし 1", via=None)
        self.allow("ふつう 2")
        self.assertEqual(self.flush(), [f"✅ Mac で許可\tBash: ふつう 1{QUIET}", "✅ Mac で許可 ほか2件\tBash 2"])
        self.allow("印なし 2", via=None)
        self.allow("ふつう 3")
        self.assertEqual(self.flush()[2:], ["✅ Mac で許可\tBash: 印なし 2", f"✅ Mac で許可 ほか1件\tBash 1{QUIET}"])

    def test_phone_approvals_stay_one_line_each_with_sound(self):
        """スマホからの許可（src="remote"・_approve_remote の notify）はまとめない: 窓が開いていても 1 件ごとにすぐ・音つき。"""
        self.allow("Mac の 1 件目")                                              # 窓を開く（最初の 1 件はすぐ出る）

        def fake_approve(env, **kw):                                             # 本物の approve と同じく、通ったら notify を 1 回呼ぶ
            kw["notify"]("スマホから許可（タップ）", f"Bash: {env['n']}（スマホ）")
            return "granted", "", {"mode": "tap"}

        with mock.patch.object(self.office.office_approve, "approve", fake_approve):
            for n in range(5):
                self.assertEqual(self.office._approve_remote({"envelope": {"n": n}})[1], "granted")
        phone = [ln for ln in self.lines() if ln.startswith("スマホから許可")]
        self.assertEqual(phone, [f"スマホから許可（タップ）\tBash: {n}（スマホ）" for n in range(5)],
                         "スマホからの許可がまとめられた・遅れた・音が消えた")
        self.allow("Mac の 2 件目")
        got = self.flush()
        self.assertEqual([ln for ln in got if ln.startswith("✅")],
                         [f"✅ Mac で許可\tBash: Mac の 1 件目{QUIET}", f"✅ Mac で許可 ほか1件\tBash 1{QUIET}"])

    def test_each_time_setting_notifies_every_approval_with_sound(self):
        """⚙「許可の通知のまとめ」を毎回（OFF）に戻すと 1 件ごと・音つき（①a のまま）。値は GET で読める・真偽だけを受ける。"""
        self.assertEqual(self.request("GET", APPROVAL_PATH), (200, {"ok": True, "on": True}))
        self.assertEqual(self.request("POST", APPROVAL_PATH, {"on": "false"})[0], 400)
        self.assertEqual(self.request("POST", APPROVAL_PATH, {"on": False}, origin=False)[0], 403)
        self.assertEqual(self.request("POST", APPROVAL_PATH, {"on": False}), (200, {"ok": True, "on": False}))
        self.addCleanup(self.request, "POST", APPROVAL_PATH, {"on": True})
        self.assertEqual(self.request("GET", APPROVAL_PATH), (200, {"ok": True, "on": False}))
        cfg = json.loads((self.home / "office_config.json").read_text(encoding="utf-8"))
        self.assertEqual((cfg["approvalNotifyBatch"], cfg["projects"]), (False, {}), "ほかの鍵を壊した")
        for i in range(5):
            self.allow(f"毎回 {i}")
        self.assertIsNone(self.office._BATCH["win"], "毎回なのに窓を開いた")
        got = self.flush()
        self.assertEqual(got, [f"✅ Mac で許可\tBash: 毎回 {i}" for i in range(5)], "毎回に戻してもまとめた・音を絞った")

    def test_no_timer_means_one_line_each(self):
        """窓のタイマーを起こせない（RuntimeError）ときは窓を開かない＝1 件ごとにすぐ出す（数えたまま出せない許可を作らない）。"""
        class NoTimer:
            daemon = False

            def __init__(self, *a, **k):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")

            def cancel(self):
                pass

        with mock.patch.object(self.office.threading, "Timer", NoTimer):
            for i in range(3):
                self.allow(f"タイマーなし {i}")
        self.assertIsNone(self.office._BATCH["win"], "起こせないタイマーで窓を開いた")
        got = self.flush()
        self.assertEqual(got, [f"✅ Mac で許可\tBash: タイマーなし {i}{QUIET}" for i in range(3)], "許可を落とした")


APPROVAL_PATH = "/api/config/host_approval_notify"


if __name__ == "__main__":
    unittest.main()
