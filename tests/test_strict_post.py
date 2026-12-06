#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R142-S1-0: Origin 必須の POST（office_server._STRICT_POST・振り分けと同じ前方一致）の持ち分の門。
正本= ~/.claude/plans/r142-r144-shared.md 4 節 #15・残るリスク= docs/security-notes.md R142-1。

`X-Office-Local: 1` は同じユーザーの任意のプロセスが付けられる（curl 1 本）。任意のシェルを起こせる端末まわりの POST を、
承認の回答と同じ強さ（Origin 必須＝Handler._csrf_strict）にそろえる。ブラウザの画面は POST に Origin を自動で付ける＝画面は変わらない。
壁ではない（Origin も偽れる）＝素朴な非ブラウザの呼び出しを止めるだけ。

見るもの（一時 HOME・Handler をその場で回す＝ポートを取らない・本物の ~/.claude にも本番にも触らない）:
  - 表 ROWS（1 行 1 路）: 接頭辞が _STRICT_POST に字のまま入っている・Origin なし（X-Office-Local だけ）→ 403・別オリジン → 403・
    cross-site → 403・loopback の Origin つき → 403 以外（路がまだ無ければ 404）。Origin なしでは処理まで届かない。
  - R100-0〜R128 で入れた項目が減っていない（Origin なしは 403 のまま）。
  - 網羅（AST）: do_POST とそこから呼ぶ処理（端末の _term_post など）に出てくる路の文字列のうち、表の接頭辞の綴り
    （末尾の / と _ を外した形）に当たる物は全部 _STRICT_POST の前方一致に入っている・門は振り分けより先。
    ＝同じ接頭辞の路を足して _STRICT_POST から外すと赤。
後の段は ROWS に自分の行を足すだけ: /api/boss/＝R143-S1a（R143-S1a-2 で足した）・/api/instruct と /api/hire＝R143-S1b・
/api/config/term_replace＝M3-S3。
（/api/term/resume・replace・op は /api/term/ の接頭辞に入る＝足すのは確かめの行だけ）
"""
import ast
import http.client
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "server" / "office_server.py"
ORIGIN = "http://127.0.0.1:4780"          # ブラウザが同じオリジンの POST に付ける値（本番の画面）
DENY = "browser origin required"           # Origin の門の断りの文（do_POST）

# ── 持ち分の表（1 行 1 路・後の段は自分の行を足す）─────────────────────────────────
# 接頭辞＝_STRICT_POST に字のまま入れる物／路＝確かめる POST／本文＝Origin つきで通っても何も起こさない形／持ち主の段。
# 路がまだ無い行は「Origin つきは 404」＝後の段が路を足した瞬間から Origin 必須（黙って開かない）。
ROWS = (
    # 接頭辞               路                          本文                                       持ち主
    ("/api/term/",         "/api/term/open",           {"kind": "no-such-kind"},                  "R142-S1-0"),  # 種類が不正＝400・端末は起きない
    ("/api/term/",         "/api/term/input",          {"id": "0" * 16, "data": "aGk="},          "R142-S1-0"),  # 無い端末＝404
    ("/api/term/",         "/api/term/resize",         {"id": "0" * 16, "cols": 80, "rows": 24},  "R142-S1-0"),
    ("/api/term/",         "/api/term/close",          {"id": "0" * 16},                          "R142-S1-0"),
    ("/api/terminal/",     "/api/terminal/focus",      {"session": "sess-strict-0001"},           "R142-S1-0"),  # 偽の印だけ（OFFICE_FAKE_FOCUS）
    ("/api/host/",         "/api/host/open",           {},                                        "R142-S1-0"),  # のぞき窓（路はまだ無い）
    ("/api/funnel",        "/api/funnel",              {},                                        "R142-S1-0"),  # 計器（② で路ができた・{} は 400）
    ("/api/config/host_",  "/api/config/host_probe",   {},                                        "R142-S1-0"),  # R142 の設定の書き込みの頭（路はまだ無い）
    ("/api/config/host_",  "/api/config/host_tmux_focus", {"on": "not-a-bool"},                   "R142-S3a"),   # ⚙「tmux の窓まで切り替える」・真偽でない＝400
    ("/api/config/host_",  "/api/config/host_approval_notify", {"on": "not-a-bool"},              "R142-S1-0"),  # ①b ⚙「許可の通知のまとめ」・真偽でない＝400
    ("/api/boss/",         "/api/boss/event",          {"ev": "no-such-event"},                   "R143-S1a"),   # 表に無い事象＝400・何も書かない
    ("/api/boss/",         "/api/boss/config",         {"no-such-key": True},                     "R143-S1a"),   # 表に無い鍵＝400・設定は変わらない
)

# R100-0〜R128 で入れた項目（字のまま・減らさない）
EXISTING = ("/api/approval/reply", "/api/pair/new", "/api/pair/revoke", "/api/pair/extend",
            "/api/recipes/set", "/api/config/dialog_relay",
            "/api/config/remote_approve", "/api/approve/enroll_ticket", "/api/approve/revoke",
            "/api/providers/test", "/api/door/bot/add", "/api/door/bot/remove", "/api/door/bot/mute")


def _is_route(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/api/")


class _PostRoutes:
    """office_server.py の AST から、POST の振り分けに出てくる路を拾う（確実に読める範囲＝文字列の定数と、名前で引く路の表）。
    たどる先: do_POST・そこから self.<名前>() で呼ぶ Handler のメソッド（推移的に・端末の _term_post など）・route を引数に渡す
    モジュールの関数（door_bot_post など）。名前で引く表（DOOR_BOT_ROUTES など）は中身の路を数える。_STRICT_POST 自身は数えない。"""

    def __init__(self, text):
        tree = ast.parse(text)
        self.handler = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
        self.methods = {n.name: n for n in self.handler.body if isinstance(n, ast.FunctionDef)}
        self.funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.tables = {}
        for node in list(tree.body) + list(self.handler.body):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                strs = {c.value for c in ast.walk(node.value) if _is_route(c)}
                for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    if isinstance(t, ast.Name) and t.id != "_STRICT_POST" and strs:
                        self.tables[t.id] = strs

    def refs(self, node):
        """木の中の路（定数と、名前・self.属性で引く表の中身）。"""
        out = set()
        for n in ast.walk(node):
            if _is_route(n):
                out.add(n.value)
            elif isinstance(n, ast.Name) and n.id in self.tables:
                out |= self.tables[n.id]
            elif (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self"
                  and n.attr in self.tables):
                out |= self.tables[n.attr]
        return out

    def callees(self, node):
        """木の中の呼び出しのうち、路を振り分けうる先: self.<名前>() の Handler のメソッドと、route を引数に渡すモジュールの関数。"""
        out = []
        for n in ast.walk(node):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            if (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "self"
                    and f.attr in self.methods):
                out.append(self.methods[f.attr])
            elif isinstance(f, ast.Name) and f.id in self.funcs and any(
                    isinstance(a, ast.Name) and a.id == "route" for a in [*n.args, *(k.value for k in n.keywords)]):
                out.append(self.funcs[f.id])
        return out

    def reach(self, node):
        """node と、そこから呼ぶ先（推移的）に出てくる路。"""
        found, seen, todo = set(self.refs(node)), set(), self.callees(node)
        while todo:
            fn = todo.pop()
            if id(fn) in seen:
                continue
            seen.add(id(fn))
            found |= self.refs(fn)
            todo.extend(self.callees(fn))
        return found

    def routes(self):
        return self.reach(self.methods["do_POST"])

    def gate_and_first_dispatch(self):
        """do_POST の文の並びで (Origin の門＝_csrf_strict を呼ぶ文の番号, 最初に路を見る文の番号)。
        「路を見る」は、その文に路が書いてある場合と、路を見る仕事を呼ぶ先（メソッド・route を渡す関数）へ渡している場合の両方
        （渡した先で振り分ける形を門より上に置かれても見逃さない・別モデルの見直し 2026-11-20）。"""
        body = self.methods["do_POST"].body
        gate = next(i for i, st in enumerate(body)
                    if any(isinstance(n, ast.Attribute) and n.attr == "_csrf_strict" for n in ast.walk(st)))
        first = next(i for i, st in enumerate(body) if self.reach(st))
        return gate, first


class StrictPostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="strict_post_")
        cls.addClassCleanup(tmp.cleanup)
        home = pathlib.Path(tmp.name)
        (home / ".claude").mkdir()
        (home / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")
        cls.marker = home / "focus.marker"
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(home), "OFFICE_DATA": str(home), "OFFICE_CONFIG": str(home / "office_config.json"),
            "OFFICE_LANG": "ja", "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_PTY_SHELL": "/bin/sh",
            # 門が壊れても外へ出ない注入口: ［ターミナルを前へ］は印を書くだけ・Mac の確認は断る・通知はファイルへ・接続テストは外へ出ない
            "OFFICE_FAKE_FOCUS": str(cls.marker), "OFFICE_FAKE_CONFIRM": "deny",
            "OFFICE_FAKE_NOTIFY": str(home / "notify.log"), "OFFICE_FAKE_PROVIDER_TEST": "fail"})
        env.start()
        cls.addClassCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("office_server_strict_post_t", SRC)
        cls.office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.office)
        cls.addClassCleanup(cls.office.office_pty.close_all)

    def setUp(self):
        if self.marker.exists():
            self.marker.unlink()
        self.terms_before = len(self.office.office_pty.list_public())

    def call(self, path, body=None, headers=None, client="127.0.0.1"):
        """Handler をその場で 1 回回す（POST）。(HTTP の番号, JSON か None)。headers の値 None はその見出しを外す。"""
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
        hd = {"Host": "127.0.0.1:4780", "X-Office-Local": "1", "Origin": ORIGIN,
              "Content-Type": "application/json", "Content-Length": str(len(raw))}
        for k, v in (headers or {}).items():
            if v is None:
                hd.pop(k, None)
            else:
                hd[k] = v
        msg = http.client.HTTPMessage()           # 本物と同じく、見出しの名前の大小を区別しない
        for k, v in hd.items():
            msg[k] = v
        h = self.office.Handler.__new__(self.office.Handler)
        h.path, h.command, h.request_version = path, "POST", "HTTP/1.1"
        h.requestline = f"POST {path} HTTP/1.1"
        h.client_address = (client, 50000)
        h.headers, h.rfile, h.wfile = msg, io.BytesIO(raw), io.BytesIO()
        h.do_POST()
        head, _, rest = h.wfile.getvalue().partition(b"\r\n\r\n")
        code = int(head.split(b"\r\n", 1)[0].split()[1])
        try:
            out = json.loads(rest) if rest else None
        except ValueError:
            out = None
        return code, out

    # ── 表（1 行 1 路）────────────────────────────────────────────────
    def test_prefixes_are_in_strict_post(self):
        """表の接頭辞は _STRICT_POST に字のまま入っている（路を 1 本ずつ並べて済ませない）・行の路はその接頭辞の下。"""
        for prefix, route, _body, owner in ROWS:
            self.assertIn(prefix, self.office._STRICT_POST, f"{owner}: 接頭辞 {prefix} が _STRICT_POST に無い")
            self.assertTrue(route.startswith(prefix), f"表の行が壊れている: {route} は {prefix} の下に無い")

    def test_no_origin_is_refused(self):
        """X-Office-Local だけ（curl 1 本の形）は Origin の門で 403＝処理まで届かない。"""
        for _prefix, route, body, owner in ROWS:
            code, out = self.call(route, body, {"Origin": None})
            self.assertEqual((code, (out or {}).get("error")), (403, DENY),
                             f"{owner}: Origin なしの POST {route} が門で止まらない（{code} {out}）")
        self.assertFalse(self.marker.exists(), "Origin なしの［ターミナルを前へ］が処理まで届いた")
        self.assertEqual(len(self.office.office_pty.list_public()), self.terms_before, "門で弾いたはずなのに端末が起きた")

    def test_cross_origin_and_cross_site_are_refused(self):
        """別のオリジン・Origin: null・cross-site／same-site（別のポートの頁）は 403。"""
        for _prefix, route, body, owner in ROWS:
            for headers, why in (({"Origin": "https://evil.example"}, "別のオリジン"),
                                 ({"Origin": "null"}, "Origin: null"),
                                 ({"Sec-Fetch-Site": "cross-site"}, "Sec-Fetch-Site: cross-site"),
                                 ({"Sec-Fetch-Site": "same-site"}, "Sec-Fetch-Site: same-site")):
                code, _ = self.call(route, body, headers)
                self.assertEqual(code, 403, f"{owner}: {why} の POST {route} が {code}")
        self.assertFalse(self.marker.exists(), "別のオリジンの［ターミナルを前へ］が処理まで届いた")

    def test_loopback_origin_passes_the_gate(self):
        """ブラウザの画面（同じオリジン・Origin を自動で付ける）は今までどおり通る＝403 以外（路がまだ無ければ 404）。"""
        for _prefix, route, body, owner in ROWS:
            for headers in ({}, {"Sec-Fetch-Site": "same-origin"}):
                code, out = self.call(route, body, headers)
                self.assertNotEqual(code, 403, f"{owner}: Origin つきの POST {route} が 403（{out}）")

    def test_focus_runs_only_with_origin(self):
        """［ターミナルを前へ］: Origin なしでは処理まで届かない（印が残らない）・Origin つきでは届く（印にセッション）。"""
        body = {"session": "sess-strict-0001"}
        self.assertEqual(self.call("/api/terminal/focus", body, {"Origin": None})[0], 403)
        self.assertFalse(self.marker.exists(), "Origin なしの［ターミナルを前へ］が処理まで届いた")
        self.assertEqual(self.call("/api/terminal/focus", body)[0], 200)
        self.assertEqual(json.loads(self.marker.read_text(encoding="utf-8"))["session"], "sess-strict-0001")

    # ── 既存の項目 ────────────────────────────────────────────────────
    def test_existing_entries_are_kept(self):
        """R100-0〜R128 で入れた項目が字のまま残っている・Origin なしは 403 のまま（門の手前で止まる＝処理は走らない）。"""
        self.assertEqual([r for r in EXISTING if r not in self.office._STRICT_POST], [], "既存の Origin 必須の項目が減った")
        for route in EXISTING:
            code, out = self.call(route, {}, {"Origin": None})
            self.assertEqual((code, (out or {}).get("error")), (403, DENY), f"Origin なしの POST {route}")

    # ── 網羅（AST）────────────────────────────────────────────────────
    def test_every_post_route_under_the_prefixes_is_strict(self):
        """do_POST とそこから呼ぶ処理に出てくる路のうち、表の接頭辞の綴りに当たる物は全部 _STRICT_POST の前方一致に入っている。
        綴りは接頭辞の末尾の / と _ を外した形で見る（/api/terminal・/api/hosts のような近い綴りの路も黙って開かない）。"""
        routes = _PostRoutes(SRC.read_text(encoding="utf-8")).routes()
        # 拾い手が見えていること（何も拾えずに緑にならない）: 端末の処理（_term_post）・振り分けの本体・名前で引く表
        for seen in ("/api/term/open", "/api/term/input", "/api/term/resize", "/api/term/close",
                     "/api/terminal/focus", "/api/approval/reply", "/api/door/bot/mute"):
            self.assertIn(seen, routes, f"網羅の拾い手が {seen} を見ていない（振り分けの形が変わった？）")
        stems = tuple(sorted({prefix.rstrip("/_") for prefix, *_ in ROWS}))
        loose = sorted(r for r in routes if r.startswith(stems) and not r.startswith(self.office._STRICT_POST))
        self.assertEqual(loose, [], "Origin 必須の接頭辞に当たる POST の路が _STRICT_POST の前方一致に入っていない")

    def test_gate_comes_before_dispatch(self):
        """Origin の門（_csrf_strict）は、do_POST が最初に路を見る文より前にある（振り分けの後ろの門は表を素通りさせる）。"""
        gate, first = _PostRoutes(SRC.read_text(encoding="utf-8")).gate_and_first_dispatch()
        self.assertLess(gate, first, f"do_POST の {first} 番目の文が、門（{gate} 番目）より先に路を見ている")

    def test_gate_order_sees_delegated_dispatch(self):
        """門の順の検査は、路を見る仕事をメソッドや関数へ渡した形も「振り分け」と数える（検出器の空振りを防ぐ）。"""
        head = "class Handler:\n    def do_POST(self):\n        route = self.path\n"
        gate_st = "        if route.startswith(_STRICT_POST) and not self._csrf_strict():\n            return\n"
        cases = {
            "メソッドへ渡す": ("        if self._early(route):\n            return\n",
                         "    def _early(self, route):\n        return route == \"/api/term/resume\"\n", ""),
            "関数へ渡す": ("        if early_post(self, route):\n            return\n", "",
                       "def early_post(h, route):\n    return route.startswith(\"/api/host/\")\n"),
        }
        for why, (early, method, func) in cases.items():
            bad = func + head + early + gate_st + method
            gate, first = _PostRoutes(bad).gate_and_first_dispatch()
            self.assertLess(first, gate, f"{why}: 門より前の振り分けを見逃した")
            good = func + head + gate_st + early + method
            gate, first = _PostRoutes(good).gate_and_first_dispatch()
            self.assertLess(gate, first, f"{why}: 門の後ろの振り分けを誤って赤にした")


if __name__ == "__main__":
    unittest.main()
