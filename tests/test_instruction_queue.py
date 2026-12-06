# -*- coding: utf-8 -*-
"""R142-S2a: 受信箱の追記（1 会話 1 ファイルの上書きをやめる）の番人。

守るもの（形と掟の正本= .claude/rules/hooks.md）:
  1. 届く前の 2 通目以降を失わない（items に投函の順・`text` は全文の連結＝古い hook も全文を配る）
  2. 別プロセスの書き手（常駐・中継の配達員・MCP）が同時に投函しても失わない（受信箱の 1 本のロック・0600）
  3. hook は「開く→読む→出力→領収→消す」を全部ロックの中で行う（同じ会話の hook 2 本が同じ指示を二重に配らない）。
     出力の後・領収の前に殺されたら配り直す（at-least-once）。消す前に同一性を確かめる（ロックを取らない古い書き手の保険）
  4. 書き手のロック待ちには上限（約 3 秒＝local・mcp は理由つきの失敗・中継は InboxBusy）
  5. 同じ req_id の再投函・期限切れ・古い形・壊れた形・読めない受信箱・同じ id の二重・掃除の境界
  6. 見直しの直し: 書き手は「未配達と合わせて 4000 字」で断らない（あふれの守り＝40,000 字・200 件だけ・満杯でも 1MiB 未満）・
     hook は先頭から 4000 字までずつ配る（残りは消さずに次の起動へ・領収はその回に出した物だけ）・
     ロックが FIFO／リンクでも止まらない・リンク先を変えない・errexit を継いでも配る
実 hook（hooks/office-inbox-wait.sh）は一時 HOME（OFFICE_HOME）で動かす＝本物の ~/.claude を読まない・書かない。
このファイルは import しただけでは何も作らない（spawn の子が読み直すため）。
"""
import contextlib
import importlib.util
import io
import json
import multiprocessing as mp
import os
import shutil
import signal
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
HOOK = ROOT / "hooks" / "office-inbox-wait.sh"
SID = "sess-queue-0001"
HEAD = "📨 AIオフィス（ユーザー）からの指示: "
MORE = "（続きの {} 件は、この返事の後に届きます）"


def _load_office(home, name):
    """一時 HOME を指した office_server を読み込む（OFFICE_HOME は読み込みの間だけ差す＝他のテストへ漏らさない）。"""
    prev = os.environ.get("OFFICE_HOME")
    os.environ["OFFICE_HOME"] = str(home)
    try:
        spec = importlib.util.spec_from_file_location(name, ROOT / "server" / "office_server.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if prev is None:
            os.environ.pop("OFFICE_HOME", None)
        else:
            os.environ["OFFICE_HOME"] = prev
    return mod


def _post_many(home, tag, n, barrier):
    """別プロセスの書き手（spawn＝新しいインタプリタ＝実運用の常駐・中継の配達員・MCP と同じく別々に読み込む）。"""
    office = _load_office(home, f"office_queue_{tag}")
    barrier.wait(60)                       # 2 本がそろってから一斉に投函する（片方が先に終わって重ならない、を防ぐ）
    for i in range(n):
        ok, msg = office.post_instruction(SID, f"{tag}-{i:02d}", src="local")
        if not ok:
            raise RuntimeError(msg)


class QueueBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="office_queue_")
        cls.home = Path(cls.tmp.name)
        cls.office = _load_office(cls.home, f"office_server_queue_{cls.__name__}")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        shutil.rmtree(self.office.INBOX, ignore_errors=True)
        self.office.INBOX.mkdir(parents=True)

    @property
    def box(self):
        return self.office.INBOX / f"{SID}.json"

    @property
    def receipts(self):
        return self.office.INBOX / ".delivered"

    def doc(self):
        return json.loads(self.box.read_text(encoding="utf-8"))

    def undelivered(self):
        return [it["text"] for it in self.doc()["items"] if not (self.receipts / it["id"]).exists()]

    def history(self):
        try:
            return json.loads(self.office.HISTORY_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def post(self, text, src="local", req_id=None, session=SID):
        ok, msg = self.office.post_instruction(session, text, src=src, req_id=req_id)
        self.assertTrue(ok, msg)

    def write_box(self, doc):
        self.box.write_text(doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def replace_box(self, doc):
        """ロックを取らない書き手（配備の前から動いている前の版）と同じ置き換え＝一時ファイル＋rename（新しい inode）。"""
        tmp = self.office.INBOX / f".{SID}.json.oldwriter.tmp"
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        os.rename(tmp, self.box)

    @contextlib.contextmanager
    def hold_lock(self):
        """書き手・hook・掃除と同じロック（INBOX/_inbox.lock）をテストが握る（待って取る）。"""
        with self.office.office_common.file_flock(self.office.INBOX / "_inbox"):
            yield

    def hook_env(self, loops=3, hold_ms=None):
        # /usr/bin を先に＝本番と同じ素の Mac の python3 で hook の python を動かす（無ければ今の python の場所）
        env = {"PATH": f"/usr/bin:/bin:/usr/sbin:/sbin:{Path(sys.executable).parent}",
               "HOME": str(self.home), "OFFICE_HOME": str(self.home),
               "OFFICE_WAIT_LOOPS": str(loops), "OFFICE_WAIT_INTERVAL": "0"}
        if hold_ms:
            env["OFFICE_INBOX_TEST_HOLD_MS"] = str(hold_ms)
        return env

    def run_hook(self, loops=3, prefix=()):
        """hook を 1 回走らせる（prefix＝bash の前に置く argv・例 ["env", "SHELLOPTS=errexit"]）。"""
        return subprocess.run([*prefix, "bash", str(HOOK)], input=json.dumps({"session_id": SID}), capture_output=True,
                              encoding="utf-8", env=self.hook_env(loops), timeout=60)

    def run_hook_within(self, seconds, loops=2):
        """期限つきで hook を走らせる。→ (終了コード, 標準出力)／期限を過ぎた＝止まった＝None（python の子ごと殺す）。"""
        p = subprocess.Popen(["bash", str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=self.hook_env(loops), start_new_session=True)
        try:
            out, _ = p.communicate(json.dumps({"session_id": SID}).encode("utf-8"), timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            return None
        return p.returncode, out.decode("utf-8")

    def spawn_hook(self, loops=3, hold_ms=None):
        """hook を裏で起こす（自分のプロセスグループ＝python の子ごと殺せる）。"""
        p = subprocess.Popen(["bash", str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=self.hook_env(loops, hold_ms), start_new_session=True)
        self.addCleanup(self._reap, p)
        p.stdin.write(json.dumps({"session_id": SID}).encode("utf-8"))
        p.stdin.close()
        return p

    def start_hook(self, hold_ms):
        """出力の後・領収の前で hold_ms 待つ hook を裏で起こし、最初の 1 行（出力が出た印）を返す。"""
        p = self.spawn_hook(hold_ms=hold_ms)
        return p, p.stdout.readline().decode("utf-8")

    @staticmethod
    def _reap(p):
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)          # bash と python の子をまとめて（ロックを握ったまま残さない）
            except OSError:
                pass
            p.wait()
        p.stdout.close()


class AppendTest(QueueBase):
    def test_three_posts_are_kept_in_order(self):
        texts = ["一通目", "二通目", "三通目"]
        for t in texts:
            self.post(t)
        d = self.doc()
        self.assertEqual([it["text"] for it in d["items"]], texts)
        self.assertEqual(d["ids"], [it["id"] for it in d["items"]])
        self.assertEqual(len(set(d["ids"])), 3)
        self.assertEqual(d["text"], self.office.INBOX_SEP.join(texts))      # 古い hook は text だけ読む＝全文
        self.assertEqual(d["ts"], max(it["ts"] for it in d["items"]))      # いちばん新しい投函の時刻
        self.assertEqual((d["from"], d["ttl"]), ("office", self.office.INBOX_TTL))
        self.assertEqual([it["src"] for it in d["items"]], ["local"] * 3)
        self.assertEqual([h["text"] for h in self.history()], texts)         # 履歴は 1 投函 1 行
        self.assertEqual(stat.S_IMODE(self.box.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.office.INBOX.iterdir() if p.name.endswith(".tmp")], [])

    def test_delivered_and_expired_items_are_not_carried(self):
        """足すときに、領収済み（配ったが同一性の違いで残ったファイル）と期限切れの item は写さない。"""
        self.post("配った")
        self.post("配った2")
        self.receipts.mkdir(mode=0o700)
        for iid in self.doc()["ids"]:
            (self.receipts / iid).touch()
        self.post("三通目")
        d = self.doc()
        self.assertEqual([it["text"] for it in d["items"]], ["三通目"])
        self.assertEqual(d["text"], "三通目")
        now = time.time()
        self.write_box({"text": "古い", "ts": now - 7200, "from": "office", "ttl": 3600,
                        "items": [{"id": "a" * 32, "text": "古い", "ts": now - 7200, "src": "local"}], "ids": ["a" * 32]})
        self.post("新しい")
        self.assertEqual([it["text"] for it in self.doc()["items"]], ["新しい"])

    def test_legacy_file_is_carried_into_items(self):
        """前の版の書き手が置いた 1 通（items の無い形）は上書きせず先頭の item に写す（id は hook と同じ式）。"""
        legacy = {"text": "前の版の指示", "ts": time.time(), "from": "office", "ttl": 3600}
        self.write_box(legacy)
        self.post("新しい指示", src="mcp")
        d = self.doc()
        self.assertEqual([it["text"] for it in d["items"]], ["前の版の指示", "新しい指示"])
        self.assertEqual(d["items"][0]["id"], self.office._inbox_legacy_id(legacy))
        self.assertEqual([it["src"] for it in d["items"]], [None, "mcp"])

    def test_broken_file_is_replaced_as_new(self):
        for body in ("{broken", "[1, 2]", json.dumps({"text": "x", "ts": "abc"}), json.dumps({"ts": 10 ** 400}),
                     "[" * 100000 + "]" * 100000):
            with self.subTest(body=body[:20]):
                self.write_box(body)
                self.post("壊れの後")
                self.assertEqual([it["text"] for it in self.doc()["items"]], ["壊れの後"])
                self.box.unlink()

    def test_a_link_is_not_followed_and_is_replaced_as_new(self):
        """受信箱がリンク＝辿らない（壊れと同じ扱いで新規として置く・リンクの先は読まず書き換えない）。"""
        elsewhere = self.home / "elsewhere.json"
        body = json.dumps({"text": "リンクの先", "ts": time.time(), "from": "office", "ttl": 3600})
        elsewhere.write_text(body, encoding="utf-8")
        self.addCleanup(elsewhere.unlink)
        self.box.symlink_to(elsewhere)
        self.post("リンクの後")
        self.assertFalse(self.box.is_symlink())
        self.assertEqual([it["text"] for it in self.doc()["items"]], ["リンクの後"])
        self.assertEqual(elsewhere.read_text(encoding="utf-8"), body)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root は mode 000 でも読める")
    def test_an_unreadable_box_is_not_overwritten(self):
        """読めない受信箱（権限）を「無い」と見なして上書きしない＝投函は失敗し、積んだ未配達が残る（中継は残置して再配達）。"""
        for t in ("一通目", "二通目"):
            self.post(t)
        os.chmod(self.box, 0)
        try:
            for src in ("local", "relay"):
                with self.subTest(src=src), self.assertRaises(PermissionError):
                    self.office.post_instruction(SID, "三通目", src=src)
        finally:
            os.chmod(self.box, 0o600)
        self.assertEqual([it["text"] for it in self.doc()["items"]], ["一通目", "二通目"])
        self.assertEqual([h["text"] for h in self.history()], ["一通目", "二通目"])

    def api_instruct(self, text):
        """画面の投函の口（POST /api/instruct）を Handler でその場で 1 回回す（ポートを取らない）。→ (HTTP の番号, JSON)"""
        body = json.dumps({"session": SID, "text": text}).encode("utf-8")
        h = self.office.Handler.__new__(self.office.Handler)
        h.path, h.command, h.request_version = "/api/instruct", "POST", "HTTP/1.1"
        h.requestline = "POST /api/instruct HTTP/1.1"
        h.client_address = ("127.0.0.1", 50000)
        h.headers = {"Host": "127.0.0.1:4780", "X-Office-Local": "1", "Origin": "http://127.0.0.1:4780",
                     "Content-Type": "application/json", "Content-Length": str(len(body))}
        h.rfile, h.wfile = io.BytesIO(body), io.BytesIO()
        h.do_POST()
        head, _, rest = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b"\r\n", 1)[0].split()[1]), json.loads(rest.decode("utf-8"))

    def test_the_screen_is_told_the_inbox_failed_not_codex(self):
        """受信箱を読めないときの画面の文言は「受信箱に置けませんでした」（Codex の障害と言わない）。
        出すのは失敗の種類だけ（例外の文＝道筋は出さない）。未配達は残る。"""
        self.post("前の指示")
        os.chmod(self.box, 0)
        self.addCleanup(lambda: os.path.lexists(self.box) and os.chmod(self.box, 0o600))
        with mock.patch.dict(os.environ, {"OFFICE_LANG": "ja"}):
            code, res = self.api_instruct("読めない箱へ")
        self.assertEqual((code, res.get("ok")), (400, False), res)
        self.assertIn("受信箱に置けませんでした", res.get("error", ""))
        self.assertIn("PermissionError", res.get("error", ""))
        self.assertNotIn("Codex", res.get("error", ""))
        self.assertNotIn(str(self.home), json.dumps(res, ensure_ascii=False))
        os.chmod(self.box, 0o600)
        self.assertEqual(self.undelivered(), ["前の指示"])
        with mock.patch.dict(os.environ, {"OFFICE_LANG": "ja"}):
            code, res = self.api_instruct("読める箱へ")
        self.assertEqual((code, res.get("ok")), (200, True), res)
        self.assertEqual(self.undelivered(), ["前の指示", "読める箱へ"])

    def test_an_oversized_box_is_replaced_as_new(self):
        """上限（1MiB）を 1 バイトでも超える受信箱は壊れ扱い（hook も捨てる大きさ）＝書き手は中身を写さず新規として置く。
        ちょうど上限までは写す（境目を両側から固定する）。"""
        def legacy(size):
            doc = {"text": "大きい箱の指示", "ts": time.time(), "from": "office", "ttl": 3600, "pad": ""}
            doc["pad"] = "x" * (size - len(json.dumps(doc, ensure_ascii=False).encode("utf-8")))
            body = json.dumps(doc, ensure_ascii=False)
            self.assertEqual(len(body.encode("utf-8")), size)
            return body

        limit = self.office._INBOX_READ_MAX
        self.write_box(legacy(limit + 1))
        self.post("新しい指示")
        self.assertEqual(self.undelivered(), ["新しい指示"])
        self.box.unlink()
        self.write_box(legacy(limit))
        self.post("新しい指示")
        self.assertEqual(self.undelivered(), ["大きい箱の指示", "新しい指示"])

    def test_a_history_failure_does_not_undo_the_post(self):
        """受信箱へ置けた後に送信履歴が書けなくても、投函は成功のまま（失敗で返すと中継が配り直して二重になる）。"""
        err = io.StringIO()
        with mock.patch.object(self.office, "_record_instruction_history", side_effect=PermissionError("history")), \
                contextlib.redirect_stderr(err):
            ok, msg = self.office.post_instruction(SID, "履歴は書けない", src="relay", req_id="relay:history-0001")
        self.assertTrue(ok, msg)
        self.assertEqual(self.undelivered(), ["履歴は書けない"])
        self.assertIn("PermissionError", err.getvalue())
        self.assertNotIn("history-0001", err.getvalue())

    def test_the_lock_file_is_private(self):
        """受信箱のロックのファイルは 0600（前の版が作った 0644 も次の取得で締まる・新しく作るときも 0600）。"""
        lock = self.office.INBOX / "_inbox.lock"
        lock.write_text("", encoding="utf-8")
        os.chmod(lock, 0o644)
        self.post("締める")
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
        lock.unlink()
        self.post("作る")
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)


class LimitTest(QueueBase):
    def fill(self, sizes, char="x"):
        """sizes の長さの指示を順に投函する（char は前後の空白でない 1 字）。"""
        for n in sizes:
            self.post(char * n)

    def full_sizes(self, kind):
        """満杯にする長さの並び。chars＝つないだ `text` がちょうど INBOX_QUEUE_MAX 字／items＝ちょうど INBOX_ITEMS_MAX 件。"""
        o, sep = self.office, len(self.office.INBOX_SEP)
        if kind == "chars":
            head = [o.INBOX_TEXT_MAX] * 9
            return head + [o.INBOX_QUEUE_MAX - (sum(head) + sep * len(head))]
        each = (o.INBOX_QUEUE_MAX - sep * (o.INBOX_ITEMS_MAX - 1)) // o.INBOX_ITEMS_MAX
        return [each] * o.INBOX_ITEMS_MAX

    def test_posts_beyond_4000_in_total_are_not_refused(self):
        """見直し H2: 書き手は「未配達と合わせて 4000 字」で断らない（1 回に渡す量は hook が分ける）。2000 字×3 通は全部入り、
        `text`（古い hook が読む欄）は未配達の全文の連結（4000 字を超えてよい）。中継にも例外を投げない。"""
        texts = [f"{i}" + "あ" * 1999 for i in range(3)]
        self.post(texts[0])
        self.post(texts[1], src="mcp")
        self.post(texts[2], src="relay", req_id="relay:beyond-0003")
        d = self.doc()
        self.assertEqual([it["text"] for it in d["items"]], texts)
        self.assertEqual(d["text"], self.office.INBOX_SEP.join(texts))
        self.assertGreater(len(d["text"]), 4000)
        self.assertEqual([h["text"] for h in self.history()], texts)

    def test_the_overflow_guard_refuses_with_a_reason(self):
        """あふれの守り: 未配達をつないだ `text` が INBOX_QUEUE_MAX 字・未配達が INBOX_ITEMS_MAX 件を超えるときだけ断る
        （local・mcp は理由つきの失敗・中継は InboxFull＝ack せず残置して次周で再配達）。足さない・消さない・履歴も書かない。
        hook が配って空いた後は通る。"""
        o = self.office
        for kind, extra in (("chars", "y"), ("items", "y")):
            with self.subTest(full=kind):
                shutil.rmtree(o.INBOX, ignore_errors=True)
                o.INBOX.mkdir(parents=True)
                sizes = self.full_sizes(kind)
                self.fill(sizes)
                d = self.doc()
                if kind == "chars":
                    self.assertEqual(len(d["text"]), o.INBOX_QUEUE_MAX)         # ちょうど上限までは入る
                else:
                    self.assertEqual(len(d["items"]), o.INBOX_ITEMS_MAX)
                before, hist = self.box.read_bytes(), self.history()
                for lang, word in (("ja", "届いて"), ("en", "delivered")):
                    with self.subTest(lang=lang), mock.patch.dict(os.environ, {"OFFICE_LANG": lang}):
                        for src in ("local", "mcp"):
                            ok, msg = o.post_instruction(SID, extra, src=src)
                            self.assertFalse(ok, src)
                            self.assertIn(word, msg)
                        with self.assertRaises(OSError) as cm:
                            o.post_instruction(SID, extra, src="relay")
                        self.assertIsInstance(cm.exception, o.InboxFull)
                        self.assertIn(word, str(cm.exception))
                self.assertEqual(self.box.read_bytes(), before)                  # 足さない・消さない
                self.assertEqual(self.history(), hist)                           # 履歴も書かない
                r = self.run_hook()                                             # 先頭の分が届いた後なら通る
                self.assertEqual(r.returncode, 2, r.stderr)
                self.post(extra, src="relay", req_id=f"relay:after-{kind}")
                self.assertEqual(self.undelivered()[-1], extra)

    def test_the_item_count_guard_alone_refuses(self):
        """件数の上限だけでも断る（字数に余裕があっても 201 件目は入らない）。"""
        o = self.office
        self.fill([1] * o.INBOX_ITEMS_MAX)
        self.assertLess(len(self.doc()["text"]), o.INBOX_QUEUE_MAX // 10)
        with self.assertRaises(o.InboxFull):
            o.post_instruction(SID, "z", src="relay")
        self.assertEqual(len(self.doc()["items"]), o.INBOX_ITEMS_MAX)

    def test_a_full_box_stays_under_the_hook_read_limit(self):
        """満杯（字数の上限・件数の上限）でも、受信箱のファイルは hook の読む上限（1MiB）を下回る＝hook は壊れ扱いで捨てずに配る。
        中身は JSON の逃がしで最も膨らむ制御文字（1 字 6 バイト・本文は `text` と items の 2 か所）。"""
        o = self.office
        for kind in ("chars", "items"):
            with self.subTest(full=kind):
                shutil.rmtree(o.INBOX, ignore_errors=True)
                o.INBOX.mkdir(parents=True)
                self.fill(self.full_sizes(kind), char="\x01")
                with self.assertRaises(o.InboxFull):                            # 満杯（もう 1 通は入らない）
                    o.post_instruction(SID, "\x01", src="relay")
                size = self.box.stat().st_size
                self.assertLess(size, o._INBOX_READ_MAX, "満杯の受信箱が hook の読む上限を超えた（hook が壊れ扱いで捨てる）")
                self.assertLess(size, o._INBOX_READ_MAX * 0.6, "上限までの余裕が薄い")
                r = self.run_hook()
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertTrue(r.stdout.startswith(HEAD), r.stdout[:40])
                self.assertIn("（続きの ", r.stdout)
                self.assertTrue(self.box.exists(), "満杯の受信箱を読まずに捨てた")

    def test_a_single_full_length_post_still_fits(self):
        """1 通の上限（4000 字）ちょうどは入り、続けてもう 1 通（4000 字）も入る（合わせた長さでは断らない）。"""
        self.post("あ" * 4000)
        self.post("い" * 4000)
        self.assertEqual(self.undelivered(), ["あ" * 4000, "い" * 4000])
        ok, msg = self.office.post_instruction(SID, "う" * 4001, src="local")    # 1 通の上限は今のまま
        self.assertFalse(ok)
        self.assertIn("4000", msg)

    def test_a_writer_gives_up_after_the_bound_while_the_lock_is_held(self):
        """hook や別のプロセスがロックを握ったまま止まっても、投函は上限（約 3 秒）の後に理由つきの失敗として返る
        （全部の会話の投函が止まり続けない）。受信箱と履歴は変わらない。中継には InboxBusy（OSError＝残置して次周で再配達）。"""
        self.post("前の指示")
        before = self.box.read_bytes()
        with self.hold_lock():
            # 別スレッドで呼ぶ＝上限が壊れて待ち続ける版は、ここで止まらずに赤になる（verify の unittest には期限が無い）
            got = {}

            def call():
                t0 = time.monotonic()
                got["res"] = self.office.post_instruction(SID, "待たされた指示", src="local")
                got["took"] = time.monotonic() - t0

            th = threading.Thread(target=call, daemon=True, name="test-inbox-bound")
            th.start()
            th.join(30)
            self.assertFalse(th.is_alive(), "上限で諦めずに待ち続けた（ロックを握られている間、投函が戻らない）")
            (ok, msg), took = got["res"], got["took"]
            self.assertFalse(ok)
            self.assertIn("混んで", msg)
            self.assertGreater(took, 2.0, "上限まで待たずに諦めた")
            self.assertLess(took, 30.0, "上限で諦めずに待ち続けた")
            with mock.patch.object(self.office, "INBOX_LOCK_TRIES", 3):        # 残りの呼び手は待ちを短くして確かめる
                with mock.patch.dict(os.environ, {"OFFICE_LANG": "en"}):
                    ok, msg = self.office.post_instruction(SID, "待たされた指示", src="mcp")
                    self.assertFalse(ok)
                    self.assertIn("busy", msg)
                with self.assertRaises(OSError) as cm:
                    self.office.post_instruction(SID, "待たされた指示", src="relay")
                self.assertIsInstance(cm.exception, self.office.InboxBusy)
        self.assertEqual(self.box.read_bytes(), before)
        self.assertEqual([h["text"] for h in self.history()], ["前の指示"])
        self.post("待たされた指示")                                          # 放した後は通る
        self.assertEqual(self.undelivered(), ["前の指示", "待たされた指示"])


class ReqIdTest(QueueBase):
    def test_same_req_id_is_not_added_twice(self):
        for _ in range(3):
            self.post("同じ封筒", src="relay", req_id="relay:abc")
        self.assertEqual(len(self.doc()["items"]), 1)
        self.assertEqual(len(self.history()), 1)                            # 重複の再投函では履歴を書かない
        self.post("別の封筒", src="relay", req_id="relay:def")
        self.assertEqual(self.undelivered(), ["同じ封筒", "別の封筒"])
        r = self.run_hook()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(self.box.exists())
        self.post("同じ封筒", src="relay", req_id="relay:abc")               # 配った後（領収あり）の再配達も足さない
        self.assertFalse(self.box.exists())
        self.assertEqual(len(self.history()), 2)
        self.post("同じ封筒", src="relay", req_id="relay:abc", session="sess-queue-0002")   # 別の会話なら別の 1 通
        self.assertTrue((self.office.INBOX / "sess-queue-0002.json").exists())


class HookTest(QueueBase):
    def test_three_posts_arrive_in_one_output(self):
        texts = ["一通目", "二通目\n二行目", "三通目"]
        for t in texts:
            self.post(t)
        ids = self.doc()["ids"]
        r = self.run_hook()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertTrue(r.stdout.startswith(HEAD + "3 件"), r.stdout)
        pos = [r.stdout.index(t) for t in texts]
        self.assertEqual(pos, sorted(pos))
        self.assertEqual([r.stdout.count(f"[{i}/3] ") for i in (1, 2, 3)], [1, 1, 1])
        self.assertFalse(self.box.exists())
        self.assertEqual(sorted(p.name for p in self.receipts.iterdir()), sorted(ids))
        self.assertEqual(stat.S_IMODE(self.receipts.stat().st_mode), 0o700)
        for p in self.receipts.iterdir():
            self.assertEqual((stat.S_IMODE(p.stat().st_mode), p.stat().st_size), (0o600, 0), p.name)

    def test_single_post_keeps_the_old_wording(self):
        """1 通だけ・残り無しの出力は変更前とバイト一致（上限ちょうどの 4000 字も）。"""
        for text in ("ひとつだけ", "長" * 4000):
            with self.subTest(n=len(text)):
                self.post(text)
                r = self.run_hook()
                self.assertEqual((r.returncode, r.stdout), (2, HEAD + text + "\n"), r.stderr)
                self.assertFalse(self.box.exists())

    def test_a_long_queue_is_delivered_4000_chars_at_a_time(self):
        """見直し H2: 1 回に出すのは先頭から本文を \\n\\n でつないだ長さが 4000 字に収まる所まで。1500 字×3 通 → 1 回目は
        1・2 通目（「2 件」と最後の「続きの 1 件…」の行）・受信箱は残り・領収はその 2 つだけ → 2 回目の起動が 3 通目を配って消す。"""
        texts = [f"{i}通目" + "あ" * 1497 for i in (1, 2, 3)]
        for t in texts:
            self.post(t)
        ids = self.doc()["ids"]
        r = self.run_hook()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(r.stdout, HEAD + "2 件（送った順）\n" + f"[1/2] {texts[0]}\n\n[2/2] {texts[1]}\n\n"
                         + MORE.format(1) + "\n")
        self.assertTrue(self.box.exists(), "残りがあるのに受信箱を消した（3 通目が届かない）")
        self.assertEqual(sorted(p.name for p in self.receipts.iterdir()), sorted(ids[:2]),
                         "その回に出していない物の領収を書いた（3 通目が二度と出ない）")
        self.assertEqual(self.undelivered(), texts[2:])
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + texts[2] + "\n"), r.stderr)
        self.assertFalse(self.box.exists())
        self.assertEqual(sorted(p.name for p in self.receipts.iterdir()), sorted(ids))
        r = self.run_hook(loops=2)                                          # 全部届いた後は何も出ない
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_a_post_between_rounds_comes_after_the_rest(self):
        """回と回の間に足した 1 通は、残りの後に届く（領収済みの分は写さず、残り＋新しい 1 通の順）。"""
        texts = [f"{i}通目" + "い" * 1497 for i in (1, 2, 3)]
        for t in texts:
            self.post(t)
        r = self.run_hook()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.post("四通目")
        self.assertEqual([it["text"] for it in self.doc()["items"]], [texts[2], "四通目"])
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + f"2 件（送った順）\n[1/2] {texts[2]}\n\n[2/2] 四通目\n"),
                         r.stderr)
        self.assertFalse(self.box.exists())

    def test_the_4000_boundary_counts_the_blank_line_between_bodies(self):
        """数え方の固定: 本文を \\n\\n でつないだ長さ。1999＋2＋1999＝4000 は 1 回・2000＋2＋1999＝4001 は 2 回に分ける。"""
        for sizes, split in (((1999, 1999), False), ((2000, 1999), True)):
            with self.subTest(sizes=sizes):
                texts = ["う" * sizes[0], "え" * sizes[1]]
                for t in texts:
                    self.post(t)
                r = self.run_hook()
                self.assertEqual(r.returncode, 2, r.stderr)
                if split:
                    self.assertEqual(r.stdout, HEAD + texts[0] + "\n\n" + MORE.format(1) + "\n")
                    r = self.run_hook()
                    self.assertEqual((r.returncode, r.stdout), (2, HEAD + texts[1] + "\n"), r.stderr)
                else:
                    self.assertEqual(r.stdout, HEAD + f"2 件（送った順）\n[1/2] {texts[0]}\n\n[2/2] {texts[1]}\n")
                self.assertFalse(self.box.exists())

    def test_an_oversized_handwritten_item_goes_alone(self):
        """4000 字を超える手書きの 1 通（書き手は 1 通 4000 字までしか置かない）は、切らずにそれだけを単独で出す（最低 1 通）。"""
        now = time.time()
        big = {"id": "g" * 32, "text": "大" * 5000, "ts": now, "src": "local"}
        small = {"id": "h" * 32, "text": "小さい指示", "ts": now, "src": "local"}
        self.write_box({"text": self.office.INBOX_SEP.join([big["text"], small["text"]]), "ts": now, "from": "office",
                        "ttl": 3600, "items": [big, small], "ids": [big["id"], small["id"]]})
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + big["text"] + "\n\n" + MORE.format(1) + "\n"), r.stderr[:200])
        self.assertTrue(self.box.exists())
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "小さい指示\n"), r.stderr)
        self.assertFalse(self.box.exists())

    def test_without_a_usable_receipt_folder_everything_goes_at_once(self):
        """領収のフォルダが使えない（同じ名前のファイル・別の場所へのリンク）ときは分けずに全部を 1 回で出して消す
        （領収を書けないまま残すと、次の回も同じ物を配り続ける）。リンクの先には領収を書かない。"""
        elsewhere = self.home / "receipts-elsewhere"
        elsewhere.mkdir()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        for kind in ("file", "link"):
            with self.subTest(kind=kind):
                if kind == "file":
                    self.receipts.write_text("", encoding="utf-8")
                else:
                    self.receipts.symlink_to(elsewhere, target_is_directory=True)
                texts = ["一" * 1500, "二" * 1500, "三" * 1500]
                for t in texts:
                    self.post(t)
                r = self.run_hook()
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertTrue(r.stdout.startswith(HEAD + "3 件"), r.stdout[:40])
                self.assertNotIn("（続きの", r.stdout)
                self.assertFalse(self.box.exists())
                r = self.run_hook(loops=2)
                self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
                self.assertEqual(list(elsewhere.iterdir()), [], "リンクの先に領収を書いた")
                self.receipts.unlink()

    def test_receipts_that_cannot_be_written_do_not_split(self):
        """領収が実際には作れない（ディスクの満杯・入出力の失敗。フォルダの権限の上では書ける）ときも、分けずに全部を 1 回で
        出して消す。権限だけを見て分けると、領収が書けないまま残りを残し、同じ回を毎ターン配り直し続ける。
        再現: hook の写しの python の頭に、領収のフォルダへの作成だけを ENOSPC で失敗させる差し替えを入れる。"""
        marker = "import errno, hashlib, json, os, re, stat, sys, time\n"
        src = HOOK.read_text(encoding="utf-8")
        self.assertEqual(src.count(marker), 1, "hook の python の頭の import の行が変わった＝この再現の差し込み先を直す")
        inject = ("import errno as _e0, os as _o0\n"
                  "_real_open = _o0.open\n"
                  "def _inj_open(path, flags, *a, **k):\n"
                  "    if '/.delivered/' in str(path) and (flags & _o0.O_CREAT):\n"
                  "        raise OSError(_e0.ENOSPC, 'No space left on device (injected)')\n"
                  "    return _real_open(path, flags, *a, **k)\n"
                  "_o0.open = _inj_open\n")
        hook = self.home / "hook-enospc.sh"
        hook.write_text(src.replace(marker, marker + inject), encoding="utf-8")
        self.addCleanup(hook.unlink)
        for t in ("一" * 1500, "二" * 1500, "三" * 1500):
            self.post(t)
        r = subprocess.run(["bash", str(hook)], input=json.dumps({"session_id": SID}), capture_output=True,
                           encoding="utf-8", env=self.hook_env(3), timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertTrue(r.stdout.startswith(HEAD + "3 件"), r.stdout[:40])
        self.assertNotIn("（続きの", r.stdout)
        self.assertFalse(self.box.exists())

    def test_killed_after_the_output_the_same_instruction_comes_again(self):
        """出力の後・領収の前に hook を python の子ごと殺す＝受信箱は残り・領収は無く、次の hook が同じ指示を配り直す
        （at-least-once。領収と unlink を出力より前へ動かすと、殺された回の出力は捨てられて指示が消える）。"""
        self.post("殺されても届く")
        iid = self.doc()["ids"][0]
        p, first = self.start_hook(hold_ms=30000)
        self.assertEqual(first, HEAD + "殺されても届く\n")
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=30)
        self.assertTrue(self.box.exists(), "出力の後・領収の前に殺されたのに受信箱が消えた（指示が恒久に消える）")
        self.assertFalse((self.receipts / iid).exists(), "出力の後・領収の前に殺されたのに領収がある（配り直さない）")
        r = self.run_hook()                                                 # 殺された回のロックはカーネルが外す
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "殺されても届く\n"), r.stderr)
        self.assertFalse(self.box.exists())
        self.assertTrue((self.receipts / iid).exists())

    def test_the_hook_reads_only_under_the_lock(self):
        """ロックを握られている間、hook は何も読まず何も出さない（止まらずに次の周へ・領収も書かず消しもしない）。
        握ったまま受信箱を新しい中身へ置き換えて放すと、新しい中身だけを 1 回だけ配る（ロックを取ってから読む）。"""
        self.post("前の中身")
        with self.hold_lock():
            t0 = time.monotonic()
            r = self.run_hook(loops=2)
            self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
            self.assertLess(time.monotonic() - t0, 20, "ロックを待ち続けた")
            self.assertEqual(self.undelivered(), ["前の中身"])
            self.assertFalse(self.receipts.exists())
            p = self.spawn_hook(loops=300)                   # 裏で待つ hook（ロックが空くまで毎周試す）
            time.sleep(0.5)
            self.assertIsNone(p.poll(), "ロックを握られているのに hook が終わった")
            now = time.time()
            new = {"id": "n" * 32, "text": "新しい中身", "ts": now, "src": "local"}
            self.replace_box({"text": "新しい中身", "ts": now, "from": "office", "ttl": 3600,
                              "items": [new], "ids": [new["id"]]})
        out = p.stdout.read().decode("utf-8")
        self.assertEqual((p.wait(timeout=60), out), (2, HEAD + "新しい中身\n"))
        self.assertFalse(self.box.exists())
        r = self.run_hook(loops=2)                           # 1 回だけ（二度は出ない）
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_a_writer_that_honors_the_lock_waits_for_the_delivery(self):
        """配達の最中（出力の後・領収の前の待ち）にロックを守る書き手が投函すると、hook が放すまで待ってから置かれ、失われない
        （hook が消した後の新しい受信箱に 4 通目だけ＝1〜3 は写されず、次の起動で 4 通目だけが出る）。"""
        texts = ["一通目", "二通目", "三通目"]
        for t in texts:
            self.post(t)
        p, first = self.start_hook(hold_ms=1500)
        self.assertTrue(first.startswith(HEAD + "3 件"), first)
        self.assertIsNone(p.poll(), "hook がもう終わっていた＝待ちの中の投函を確かめられない")
        t0 = time.monotonic()
        self.post("四通目")
        waited = time.monotonic() - t0
        out = first + p.stdout.read().decode("utf-8")
        self.assertEqual(p.wait(timeout=60), 2)
        for t in texts:
            self.assertIn(t, out)
        self.assertNotIn("四通目", out)
        self.assertGreater(waited, 0.2, "書き手が hook のロックを待たずに置いた")
        self.assertEqual([it["text"] for it in self.doc()["items"]], ["四通目"],
                         "hook が配っている最中の受信箱に書き手が足した（ロックの外で読む→足す→置き換えた）")
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "四通目\n"), r.stderr)
        self.assertFalse(self.box.exists())

    def test_an_old_writer_without_the_lock_is_not_deleted(self):
        """ロックを取らない古い版の書き手（配備の前から動いている書き手＝一時ファイル＋rename で 1 通に上書き）が、配達の最中
        （出力の後・領収の前の待ち）に受信箱を置き換えても、hook はその新しいファイルを消さない（読んだ fd と同一かを確かめる）。"""
        for t in ("一通目", "二通目"):
            self.post(t)
        p, first = self.start_hook(hold_ms=1500)
        self.assertTrue(first.startswith(HEAD + "2 件"), first)
        self.assertIsNone(p.poll(), "hook がもう終わっていた＝配達の最中の上書きを確かめられない")
        self.replace_box({"text": "古い書き手の指示", "ts": time.time(), "from": "office", "ttl": 3600})
        p.stdout.read()
        self.assertEqual(p.wait(timeout=60), 2)
        self.assertTrue(self.box.exists(), "配達の最中に置き換わった新しいファイルを消した（古い書き手の指示が消える）")
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "古い書き手の指示\n"), r.stderr)
        self.assertFalse(self.box.exists())

    def test_a_duplicated_id_is_delivered_once(self):
        """同じ id が items に 2 回ある受信箱（手で写した・壊れた書き手）でも、その指示は 1 回だけ出る。"""
        now = time.time()
        it = {"id": "d" * 32, "text": "一度だけ", "ts": now, "src": "local"}
        self.write_box({"text": self.office.INBOX_SEP.join(["一度だけ"] * 2), "ts": now, "from": "office", "ttl": 3600,
                        "items": [it, dict(it)], "ids": [it["id"]] * 2})
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "一度だけ\n"), r.stderr)
        self.assertFalse(self.box.exists())

    def test_expired_items_are_not_delivered(self):
        now = time.time()
        old = {"id": "a" * 32, "text": "古い", "ts": now - 7200, "src": "local"}
        new = {"id": "b" * 32, "text": "新しい", "ts": now, "src": "local"}
        self.write_box({"text": "古い\n\n---\n\n新しい", "ts": now, "from": "office", "ttl": 3600,
                        "items": [old, new], "ids": [old["id"], new["id"]]})
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "新しい\n"), r.stderr)
        self.assertFalse(self.box.exists())
        self.write_box({"text": "古い", "ts": now - 7200, "from": "office", "ttl": 3600, "items": [old], "ids": [old["id"]]})
        r = self.run_hook(loops=2)                                          # 全部が期限切れ＝出さずに消して待機を続ける
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertFalse(self.box.exists())

    def test_all_receipted_file_is_removed_and_the_wait_goes_on(self):
        self.post("配った")
        self.post("配った2")
        self.receipts.mkdir(mode=0o700)
        for iid in self.doc()["ids"]:
            (self.receipts / iid).touch()
        r = self.run_hook(loops=2)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertFalse(self.box.exists())

    def test_legacy_file_is_delivered(self):
        legacy = {"text": "古い形の指示", "ts": time.time(), "from": "office", "ttl": 3600}
        self.write_box(legacy)
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "古い形の指示\n"), r.stderr)
        self.assertFalse(self.box.exists())
        self.assertTrue((self.receipts / self.office._inbox_legacy_id(legacy)).exists())
        self.write_box('{"text":"hookテスト","ts":1}')                       # verify ▶6 と同じ形（ttl なし＝期限なし）
        r = self.run_hook()
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "hookテスト\n"), r.stderr)

    def test_broken_files_are_removed_and_the_wait_goes_on(self):
        for body in ("{broken", "[1, 2]", "", json.dumps({"text": "x", "ts": "abc"}),
                     json.dumps({"items": [{"id": "../escaped", "text": "y"}], "ts": time.time()})):
            with self.subTest(body=body[:20]):
                self.write_box(body)
                r = self.run_hook(loops=2)
                self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
                self.assertFalse(self.box.exists())
        for escape in (self.office.INBOX / "escaped", self.office.INBOX.parent / "escaped"):
            self.assertFalse(escape.exists(), "形の違う id で領収のフォルダの外に書いた")
        elsewhere = self.home / "hook-elsewhere.json"                       # リンクは辿らない（先は読まず消さない）
        elsewhere.write_text(json.dumps({"text": "リンクの先", "ts": time.time()}), encoding="utf-8")
        self.addCleanup(elsewhere.unlink)
        self.box.symlink_to(elsewhere)
        r = self.run_hook(loops=2)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertFalse(os.path.lexists(self.box))
        self.assertTrue(elsewhere.exists())

    def test_an_oversized_box_is_discarded_unread(self):
        """1MiB を超える受信箱は読まずに捨てる（出力に載せない・待機は続く）。"""
        self.write_box(json.dumps({"text": "大きすぎる", "ts": time.time(), "pad": "x" * (1 << 20)}))
        r = self.run_hook(loops=2)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertFalse(self.box.exists())

    def test_no_python_on_a_turn_without_a_file(self):
        """ファイルが無い周は python を起こさない（会話の id を読む 1 回だけ）。ある周は配る 1 回が足されるだけ。"""
        log = self.home / "py.log"
        wrap = self.home / "pywrap"
        wrap.write_text(f'#!/bin/bash\necho x >> "{log}"\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        wrap.chmod(0o755)
        cache = self.home / ".claude" / ".office_python"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(str(wrap), encoding="utf-8")
        self.addCleanup(cache.unlink)
        r = self.run_hook(loops=5)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log.read_text().count("x"), 1)
        self.post("届ける")
        log.write_text("")
        r = self.run_hook(loops=5)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(log.read_text().count("x"), 2)


class ConcurrentWritersTest(QueueBase):
    def test_two_processes_posting_fifty_each_lose_nothing(self):
        ctx = mp.get_context("spawn")                       # 新しいインタプリタ＝モジュールの状態を持ち越さない
        barrier = ctx.Barrier(2)
        tags = ("p0", "p1")
        procs = [ctx.Process(target=_post_many, args=(str(self.home), tag, 50, barrier)) for tag in tags]
        for p in procs:
            p.start()
        for p in procs:
            p.join(120)
            if p.is_alive():
                p.kill()
                p.join()
            self.assertEqual(p.exitcode, 0, "書き手が例外で落ちた")
        d = self.doc()
        texts = [it["text"] for it in d["items"]]
        self.assertEqual(len(texts), 100, "同時の投函で消えた指示がある（ロックの外で読む→足す→置き換えた）")
        self.assertEqual(set(texts), {f"{t}-{i:02d}" for t in tags for i in range(50)})
        for t in tags:
            mine = [x for x in texts if x.startswith(t)]
            self.assertEqual(mine, sorted(mine))                             # 書き手ごとの順は保たれる
        self.assertEqual(len(set(d["ids"])), 100)
        self.assertEqual([p.name for p in self.office.INBOX.iterdir() if p.name.endswith(".tmp")], [])


class HardenTest(QueueBase):
    """見直しの直し（M5・M6・M7）: ロックの開き方と hook のシェル。"""

    @staticmethod
    def _release_fifo(path):
        """FIFO を開いて待っている書き手が残っていたら放す（読み手として開いて閉じる＝待ちが戻る・止まる版の後始末）。"""
        try:
            os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
        except OSError:
            pass

    def post_in_thread(self, src, limit=10.0):
        """書き手を別スレッドで呼ぶ（止まる版は join の期限で赤にする）。→ (止まったか, 結果か例外)"""
        got = {}

        def call():
            try:
                got["res"] = self.office.post_instruction(SID, "ロックの後の指示", src=src)
            except BaseException as e:          # noqa: BLE001 - 例外の型を見る
                got["res"] = e

        th = threading.Thread(target=call, daemon=True, name=f"test-lock-{src}")
        th.start()
        th.join(limit)
        return th.is_alive(), got.get("res")

    def test_a_fifo_lock_stops_neither_the_hook_nor_the_writer(self):
        """M5: _inbox.lock が読み手のいない FIFO でも、hook は 2 秒以内に rc 0・無出力・受信箱は無傷（取れなかった扱い＝
        何も読まない）。書き手は止まらずに OSError（全部の会話の投函が止まらない・中継は残置して次周）。"""
        self.post("届く前の指示")
        before = self.box.read_bytes()
        lock = self.office.INBOX / "_inbox.lock"
        lock.unlink()
        os.mkfifo(lock, 0o600)
        self.addCleanup(self._release_fifo, lock)
        res = self.run_hook_within(2.0, loops=2)
        self.assertIsNotNone(res, "hook が FIFO のロックを開いたまま止まった")
        self.assertEqual(res, (0, ""))
        self.assertEqual(self.box.read_bytes(), before)
        self.assertFalse(self.receipts.exists())
        for src in ("local", "relay"):
            with self.subTest(src=src):
                stuck, res = self.post_in_thread(src)
                self.assertFalse(stuck, "書き手が FIFO のロックを開いたまま止まった")
                self.assertIsInstance(res, OSError, res)
        self.assertEqual(self.box.read_bytes(), before)
        self.assertTrue(stat.S_ISFIFO(lock.lstat().st_mode))                  # 置き換えたり消したりもしない

    def test_a_linked_lock_is_refused_and_its_target_keeps_its_mode(self):
        """M7: _inbox.lock がリンクなら、書き手は断る（リンク先を開いて fchmod で 0600 に変えない）。hook も取れなかった扱い。"""
        self.post("前の指示")
        before = self.box.read_bytes()
        target = self.home / "lock-target"
        target.write_text("中身", encoding="utf-8")
        os.chmod(target, 0o755)
        self.addCleanup(lambda: target.unlink(missing_ok=True))
        lock = self.office.INBOX / "_inbox.lock"
        lock.unlink()
        lock.symlink_to(target)
        for src in ("local", "mcp", "relay"):
            with self.subTest(src=src):
                stuck, res = self.post_in_thread(src)
                self.assertFalse(stuck)
                self.assertIsInstance(res, OSError, res)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755, "リンク先の権限を変えた")
        self.assertEqual(target.read_text(encoding="utf-8"), "中身")
        self.assertTrue(lock.is_symlink())
        self.assertEqual(self.box.read_bytes(), before)
        r = self.run_hook(loops=2)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual(self.box.read_bytes(), before)

    def test_other_lock_users_open_the_same_way(self):
        """設定・履歴など file_flock のほかの使い手も同じ開き方（リンク先の権限を変えない・FIFO で止まらない）。"""
        common = self.office.office_common
        target = self.home / "flock-target"
        target.write_text("", encoding="utf-8")
        os.chmod(target, 0o755)
        self.addCleanup(lambda: target.unlink(missing_ok=True))
        linked = self.home / "linked.json.lock"
        linked.symlink_to(target)
        self.addCleanup(lambda: linked.unlink(missing_ok=True))
        with self.assertRaises(OSError):
            with common.file_flock(self.home / "linked.json"):
                pass
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        fifo = self.home / "fifo.json.lock"
        os.mkfifo(fifo, 0o600)
        self.addCleanup(lambda: fifo.unlink(missing_ok=True))
        self.addCleanup(self._release_fifo, fifo)
        got = {}

        def take():
            try:
                with common.file_flock(self.home / "fifo.json"):
                    got["res"] = "locked"
            except OSError as e:
                got["res"] = e

        th = threading.Thread(target=take, daemon=True, name="test-flock-fifo")
        th.start()
        th.join(10)
        self.assertFalse(th.is_alive(), "file_flock が FIFO のロックで止まった")
        self.assertIsInstance(got.get("res"), OSError)

    def test_the_hook_still_delivers_under_inherited_errexit(self):
        """M6: 起動の環境から SHELLOPTS=errexit を継いでも（`env SHELLOPTS=errexit` で bash を起こす）、hook は配って rc 2
        （read -d '' の 1 や python の 0 以外で hook ごと 1 で終わらない）。配る物が無い・壊れたときは rc 0。"""
        errexit = ("env", "SHELLOPTS=errexit")
        self.post("errexit でも届く")
        r = self.run_hook(prefix=errexit)
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "errexit でも届く\n"), r.stderr)
        self.write_box("{broken")
        r = self.run_hook(loops=2, prefix=errexit)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertFalse(self.box.exists())

    def test_the_hook_still_delivers_under_inherited_noclobber(self):
        """起動の環境から noclobber を継いでも、前の世代の pidfile を書き換えて待機に入り、配る
        （書けないと、最初の周で「交代した」と見て退場し、何も配らない）。"""
        (self.office.INBOX / f".{SID}.pid").write_text("1\n", encoding="utf-8")     # 前の世代の pidfile
        self.post("noclobber でも届く")
        r = self.run_hook(prefix=("env", "SHELLOPTS=noclobber"))
        self.assertEqual((r.returncode, r.stdout), (2, HEAD + "noclobber でも届く\n"), r.stderr)


class PruneTest(QueueBase):
    def aged(self, path, age, body=""):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        os.utime(path, (self.now - age, self.now - age))
        return path

    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.office._LAST_PRUNE[0] = 0

    def test_prune_removes_old_receipts_and_stray_temp_files(self):
        o = self.office
        gone = [self.aged(self.receipts / ("a" * 32), o.INBOX_TTL * 2 + 60),
                self.aged(o.INBOX / f".{SID}.json.abcd1234.tmp", o.INBOX_TMP_LITTER + 60),   # 書き手の一時ファイル
                self.aged(o.INBOX / f".{SID}.tmp", o.INBOX_TMP_LITTER + 60),                # 前の版の一時ファイル
                self.aged(self.box, o.INBOX_TTL * 2 + 60, "{}")]
        kept = [self.aged(self.receipts / ("b" * 32), 60),
                self.aged(self.receipts / ("c" * 32), o.INBOX_TTL + 60),   # 期限（TTL）は過ぎたが 2 倍に届かない領収
                self.aged(o.INBOX / ".sess-queue-0002.json.efgh5678.tmp", 5),
                self.aged(o.INBOX / "_inbox.lock", 30 * 86400),
                self.aged(o.INBOX / "_keep.tmp", 30 * 86400)]
        self.assertEqual(o.prune_inbox_litter(self.now), len(gone))
        for p in gone:
            self.assertFalse(p.exists(), p.name)
        for p in kept:
            self.assertTrue(p.exists(), p.name)

    def test_prune_leaves_an_old_box_while_the_lock_is_held(self):
        old = self.aged(self.box, self.office.INBOX_TTL * 2 + 60, "{}")
        with self.hold_lock():
            self.office.prune_inbox_litter(self.now)
        self.assertTrue(old.exists(), "書き手のロックを握られている間に受信箱を消した")

    def test_prune_keeps_a_box_appended_after_the_listing(self):
        """掃除が一覧を取った後・ロックを取る前に追記が入った受信箱は、ロックの中で古さを確かめ直して消さない。"""
        self.aged(self.box, self.office.INBOX_TTL * 2 + 60, "{}")
        real = self.office._inbox_try_lock

        def append_then_lock():
            self.post("一覧の後の追記")
            return real()

        with mock.patch.object(self.office, "_inbox_try_lock", append_then_lock):
            self.office.prune_inbox_litter(self.now)
        self.assertTrue(self.box.exists(), "一覧の後に追記が入った受信箱を消した（届く前の指示が消える）")
        self.assertEqual(self.undelivered(), ["一覧の後の追記"])


if __name__ == "__main__":
    unittest.main()
