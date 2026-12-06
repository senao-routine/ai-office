#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R122: 明るい 3 列の画面の操作・実投函・部屋・4 形状を検査する。

固定ワールドを配り、描画の確認と実サーバーへの inbox / reply 投函を分けて確かめる。
Playwright を使用するため verify ▶7 / dev.sh --app-smoke から実行する。
"""
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.request
import time
from copy import deepcopy
from urllib.parse import parse_qs, urlparse

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / "artifacts" / ".tmp"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
from ui_shot import SWIFTSHADER, VIEWPORT, free_port  # noqa: E402
from _fake_agents_cli import make_fake_claude, roster_with  # noqa: E402

WORLD = ROOT / "tests" / "fixtures" / "world" / "basic.json"
VIEWPORTS = ((1440, 900), (1280, 800), (1024, 768), (390, 844))
ACTIVITY = [
    {"k": "u", "t": "スマートフォンでも読める画面にしてください", "ts": 1753799800},
    {"k": "a", "t": "画面の幅を確かめて、文章が折り返すように直しました。", "ts": 1753799810},
    {"k": "tool", "id": "app-smoke-read", "n": "Read", "t": "ui/example.js", "ts": 1753799820},
    {"k": "res", "for": "app-smoke-read", "rl": 12, "ts": 1753799821},
]
# R123-B: 会話の末尾に質問（選択肢つき）があるセッションの行。セッションごとに差し替える（既定は ACTIVITY）
ACTIVITY_BY_SESSION = {}


def start_server(port, home, extra=None):
    """既存 smoke と同じサーバーを、ほかのテストと共有しない一時 home で起動する（extra＝足す環境変数・S2a の偽の CLI など）。"""
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server" / "office_server.py"), "--port", str(port)],
        cwd=str(ROOT), env={**os.environ, "OFFICE_HOME": str(home), **(extra or {})},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.2):
                return proc
        except OSError:
            time.sleep(.1)
    proc.terminate()
    proc.wait(timeout=5)
    raise RuntimeError("スモーク用サーバーが起動しませんでした")


def wait_file(path, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(.1)
    raise AssertionError(f"実投函ファイルが作られない: {path.name}")


def start_heartbeat(approvals):
    """掲示（<session>.<askId>.json）へ、本物の承認フックと同じ 1 秒ごとの心拍を打ち続ける → 止める関数。
    サーバーは心拍が ASK_STALE（10 秒）止まった掲示を幽霊と見なして返事を断る。SwiftShader の画面は負荷が高いと注入やクリックに
    10 秒以上かかる（2026-11-21・load 190 で固定時刻のページの注入 17 秒＋クリック 15 秒）＝書いた 1 回きりだと、押す前に期限が切れる。"""
    stop = threading.Event()

    def beat():
        while not stop.wait(1.0):
            try:
                postings = [f for f in approvals.glob("*.json") if not f.name.endswith(".reply.json")]
            except OSError:
                continue                          # 置き場ごと片づけられた（検査の終わり）
            for posting in postings:
                try:
                    os.utime(posting)
                except OSError:
                    pass                          # 答えた・片づけた掲示

    thread = threading.Thread(target=beat, name="smoke-ask-heartbeat", daemon=True)
    thread.start()

    def halt():
        stop.set()
        thread.join(timeout=3)
    return halt


# ── R142-S1-0 ②: 手数の予算（骨組み）────────────────────────────────────────────────
# 答える・打ち始めるまでの操作（クリック・キー）を数えて固定する（計画 ~/.claude/plans/r142-gap.md 3.8 の「手数」）。
# 数えるのは、その人の会話が中央に出てから答えが届くまで（人を選ぶ手は数えない・打った字は数えない）。
# 値は今の画面で数えた手数。後の段が自分の行を締めて数え方を足す: 入力欄 0（S1-A1a・選ぶと入力欄にフォーカス＝締めた）／
# 質問 1 問 1（S1-A1b）／複数問 問数＋1（S1-B）／許可 1・種類が分からない掲示だけ 2（S1-A2・数字キーで数えて締めた）。None はまだ数えない行。
HAND_BUDGET = {"permission": 1, "permission_twice": 2, "question": 1, "multi": None, "input": 0}


class Hands:
    """手の数え手: click・press を 1 手と数えてから Playwright に渡す。"""

    def __init__(self):
        self.n = 0

    def click(self, locator, **kw):
        self.n += 1
        locator.click(**kw)

    def press(self, locator, key):
        self.n += 1
        locator.press(key)


def check_hands(kind, used):
    budget = HAND_BUDGET[kind]
    assert budget is not None, f"手数の予算の {kind} はまだ数えない行（数え方を足す段が予算も決める）"
    assert used <= budget, f"手数の予算を超えた: {kind} {used} 手 > 予算 {budget} 手"
    return used


def selected(page):
    return page.evaluate("""() => {
      const v = window.__office.debug.selected;
      return typeof v === 'function' ? v() : v;
    }""")


# ── R142-S1-A1a: キーと流れ（許可以外）────────────────────────────────────────────────
# J／K＝あなたの番の前後（順は一覧の番号＝listGroups().turn）・/＝一覧の検索・答えたら 0.7 秒で次の番へ・フォーカスの決まり・
# 報告パネルの旗（bossOpen）・押しっぱなし（repeat）・入力欄／端末／モーダル／シート／変換中は効かない。
TURN_A, TURN_B, TURN_D = "sess-fixture-0003", "sess-fixture-0004", "sess-fixture-0002"
ADVANCE_MS = 700   # ui/core/turnnav.js の ANSWER_ADVANCE_MS（下の検査が画面から読み直して照合する）


def turn_world(world, approvals, asks, details=None):
    """表示と実掲示に同じ待ちを置く。Use matching asks for the rendered world and reply files."""
    w = json.loads(json.dumps(world))
    by = {sid: ({"tool": "Bash", "kind": "permission", "title": "npm test", "options": [],
                 **(details or {}).get(sid, {}), "askId": aid}, minutes) for sid, aid, minutes in asks}
    for r in [*w["roster"], *w.get("employees", []), *(b for p in w["roster"] for b in (p.get("sessions") or []))]:
        sid = r.get("session")
        if sid in by:
            ask, minutes = by[sid]
            r.update({"attention": True, "approvalMin": minutes, "listening": False, "ask": ask,
                      "question": ask["title"] if ask["kind"] == "question" else "",
                      "questionOptions": [{"label": label} for label in ask["options"]]})
        else:
            r.update({"attention": False, "approvalMin": 0, "question": ""})
            r.pop("ask", None)
            r.pop("questionOptions", None)
    now = time.time()
    for sid, (ask, _) in by.items():
        (approvals / f"{sid}.{ask['askId']}.json").write_text(json.dumps({
            **ask, "session": sid, "ts": now, "deadline": now + 600, "pid": 1}), encoding="utf-8")
    return w


def turn_rows(page):
    """一覧の「あなたの番」の行（session, 番号）。"""
    return page.locator("#app-attention-list .app-session-row").evaluate_all(
        "rows => rows.map(r => [r.dataset.appSession, r.querySelector('.app-row-dot').textContent])")


def active_of(page):
    return page.evaluate("() => document.activeElement?.id || document.activeElement?.tagName || ''")


def check_turn_keys(page, context, url, world, approvals, chosen, errors):
    """R142-S1-A1a（計画の完了条件 2）。直前の節が中央のカードで chosen の許可に答えた直後に呼ぶ。終わりは chosen を一覧で選び、
    入力欄にフォーカス・既定の world に戻して返す。/api/office の取り直しが注入した world を戻さないよう、この節の間は同じ world を返す。"""
    current = {"w": world}

    def serve(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(current["w"], ensure_ascii=False))

    def show(w):
        current["w"] = w
        page.evaluate("w => window.__office.inject(w)", w)

    seq = [0]

    def aid():
        seq[0] += 1
        return f"{seq[0]:04x}" + "e" * 28

    replies = lambda: sorted(p.name for p in approvals.glob("*.reply.json"))  # noqa: E731
    blur = lambda: page.evaluate("() => document.activeElement?.blur()")  # noqa: E731
    pick_row = lambda sid: page.locator(f'#app-attention-list .app-session-row[data-app-session="{sid}"]').click()  # noqa: E731
    allow = lambda: page.locator("#app-answer button[data-answer]").filter(has_text="許可").first.click()  # noqa: E731
    assert page.evaluate("async () => (await import('/ui/core/turnnav.js')).ANSWER_ADVANCE_MS") == ADVANCE_MS, \
        "テストの 0.7 秒が ui/core/turnnav.js の ANSWER_ADVANCE_MS とずれた"
    page.route("**/api/office*", serve)
    try:
        # 0) 直前の許可（中央のカード）でも、届いてから 0.7 秒で次の番（番号 1 の質問）へ進む
        page.wait_for_function("(s) => window.__office.debug.selected() !== s", arg=chosen, timeout=10000)
        first = turn_rows(page)[0][0]
        assert selected(page) == first, f"答えた後に一覧の番号 1 へ進まない: {selected(page)} / {turn_rows(page)}"

        # 1) 待ち 2 件。番の行ではない行（R143 のボスの下書きの別枠に見立てた行）を足しても、J／K はそこへ行かない
        show(turn_world(world, approvals, [(TURN_A, aid(), 3), (TURN_B, aid(), 2)]))
        rows = turn_rows(page)
        assert rows == [[TURN_A, "1"], [TURN_B, "2"]], f"前提: 待ち 2 件の一覧の番号が違う: {rows}"
        page.evaluate("""(s) => { const f = document.createElement('div'); f.id = 'a1a-boss-drafts';
            const b = document.createElement('button'); b.type = 'button'; b.className = 'app-session-row';
            b.dataset.appSession = s; b.textContent = 'ボスの下書き 1'; f.append(b);
            document.querySelector('#app-attention-list').after(f); }""", chosen)
        page.locator(f'#app-people .app-session-row[data-app-session="{chosen}"]').click()
        assert selected(page) == chosen and active_of(page) == "app-input", \
            f"待ちの無い人を一覧で選んでも入力欄にフォーカスしない: {active_of(page)}"
        blur()
        walk = []
        for key in ("j", "j", "j", "k", "k"):
            page.keyboard.press(key)
            walk.append(selected(page))
        assert walk == [TURN_A, TURN_B, TURN_A, TURN_B, TURN_A], f"J／K が一覧の番号の順に回らない: {walk}"
        assert active_of(page) == "BODY", f"J／K がフォーカスを動かした: {active_of(page)}"
        print("  ✓ R142-S1-A1a J／K: 一覧の番号の順に次へ・前へ（端は回る・番の行の外へ出ない）・フォーカスを動かさない・答えた後は 0.7 秒で番号 1 へ")

        # 2) 押しっぱなし: Playwright は押したままの down に repeat を付ける（前提を入力欄で確かめてから）
        page.evaluate("""() => { const i = document.createElement('input'); i.id = 'a1a-probe'; document.body.append(i);
            window.__a1aRep = []; i.addEventListener('keydown', (e) => window.__a1aRep.push(e.repeat)); i.focus(); }""")
        for _ in range(3):
            page.keyboard.down("j")
        page.keyboard.up("j")
        assert page.evaluate("() => window.__a1aRep") == [False, True, True], "前提: 押したままの down に repeat が付かない"
        page.evaluate("() => document.querySelector('#a1a-probe').remove()")
        for key, want in (("j", TURN_B), ("k", TURN_A)):
            for _ in range(11):                       # 1 回目＋repeat 10 回
                page.keyboard.down(key)
            page.keyboard.up(key)
            assert selected(page) == want, f"押しっぱなしの {key} で 2 歩以上動いた: {selected(page)}"

        # 3) 効かない所: 入力欄・端末・モーダル・シート・変換中・部屋を大きく開いた間
        before = replies()
        page.locator("#app-input").click()
        for key in ("j", "k", "/"):
            page.keyboard.press(key)
        assert selected(page) == TURN_A and page.locator("#app-input").input_value() == "jk/", \
            f"入力欄で J／K／/ が効いた: {selected(page)} {page.locator('#app-input').input_value()!r}"
        page.locator("#app-input").fill("")
        page.evaluate("""() => { const x = document.createElement('div'); x.className = 'xterm'; x.id = 'a1a-xterm';
            const d = document.createElement('div'); d.tabIndex = 0; x.append(d); document.querySelector('#app-terminal').after(x); d.focus(); }""")
        page.keyboard.press("j")
        page.keyboard.press("1")                      # 端末の枠（入力欄でない）の数字も隠しトレイへ流さない
        time.sleep(0.4)
        assert selected(page) == TURN_A and replies() == before, "端末（xterm）の中で J が効いた・数字が隠しトレイへ流れた"
        page.evaluate("() => document.querySelector('#a1a-xterm').remove()")
        page.locator("#btn-settings").click()
        page.wait_for_function("() => !document.querySelector('#modalwrap').hidden", timeout=5000)
        page.keyboard.press("j")
        assert selected(page) == TURN_A, "モーダルが開いている間に J が効いた"
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=5000)
        page.locator("#app-answer button[data-answer]").filter(has_text="自由に書く").first.click()
        page.wait_for_function("() => !document.querySelector('#sheet').hidden", timeout=5000)
        blur()
        page.keyboard.press("j")
        assert selected(page) == TURN_A, "シートが開いている間に J が効いた"
        page.locator("#sheetclose").click()
        page.wait_for_function("() => document.querySelector('#sheet').hidden", timeout=5000)
        blur()
        page.evaluate("""() => {
          const fire = (init) => { const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
            if (init.keyCode && e.keyCode !== init.keyCode) Object.defineProperty(e, 'keyCode', { get: () => init.keyCode });
            document.body.dispatchEvent(e); };
          fire({ key: 'j', isComposing: true }); fire({ key: 'k', keyCode: 229 }); fire({ key: '/', isComposing: true }); }""")
        assert selected(page) == TURN_A and active_of(page) == "BODY", "変換中のキーで J／K／/ が効いた"
        page.evaluate("() => window.__office.debug.setRoomWide(true, { save: false })")
        page.keyboard.press("j")
        assert selected(page) == TURN_A, "部屋を大きく開いて会話を覆っている間に J が効いた"
        page.evaluate("() => window.__office.debug.setRoomWide(false, { save: false })")
        assert replies() == before, "効かない所の操作で答えが出た"
        print("  ✓ R142-S1-A1a 押しっぱなし（repeat 10 回）でも 1 歩だけ・入力欄／端末／モーダル／シート／変換中／部屋を大きく開いた間は効かない")

        # 4) 報告パネルの旗（R143-S2a が立てる）: 立っている間は J・K・数字・/ を送っても何も起きない（reply 0・選択も動かない・
        #    隠しトレイも答えない）。外すと元どおり効く。この掲示は段が無い（旧 hook の形）＝S1-A2 でも 1 を 1 回では許可しない（2 回押しの 1 回目）
        blur()
        page.evaluate("() => { document.documentElement.dataset.bossOpen = '1'; }")
        for key in ("j", "k", "1", "2", "/"):          # 1 つずつ確かめる（J と K を続けて押すと 2 件では行って戻って見分けられない）
            page.keyboard.press(key)
            time.sleep(0.2)
            assert selected(page) == TURN_A and active_of(page) == "BODY" and replies() == before, \
                f"報告パネルの旗の間に {key} が効いた: {selected(page)} {active_of(page)} {replies()}"
        page.evaluate("() => { delete document.documentElement.dataset.bossOpen; }")
        page.keyboard.press("1")
        time.sleep(0.4)
        assert replies() == before, "段の無い掲示に 1 を 1 回で答えた・隠しトレイへ流れた"
        page.keyboard.press("j")
        assert selected(page) == TURN_B, "旗を外しても J が効かない"
        page.keyboard.press("k")
        print("  ✓ R142-S1-A1a 報告パネルの旗（bossOpen）の間は J・K・数字・/ が何も起こさない（reply 0・選択そのまま）・外すと元どおり")

        # 5) / で検索の欄へ（/ の字は入らない）→ 名前を打って Enter＝一致した先頭の行。待ちがあればカードが先（入力欄へ移さない）・
        #    無ければ入力欄にフォーカス。検索は空に戻る
        page.keyboard.press("/")
        assert active_of(page) == "app-search" and page.locator("#app-search").input_value() == "", \
            f"/ で検索の欄へ入らない（または / の字が入った）: {active_of(page)}"
        name_b = page.locator(f'#app-attention-list .app-session-row[data-app-session="{TURN_B}"] .app-row-name').inner_text()
        page.locator("#app-search").fill(name_b)
        page.locator("#app-search").press("Enter")
        assert selected(page) == TURN_B and page.locator("#app-search").input_value() == "" \
            and active_of(page) not in ("app-input", "app-search"), f"検索の Enter で待ちのある人を選べない: {selected(page)} {active_of(page)}"
        page.keyboard.press("/")
        name_c = page.locator(f'#app-people .app-session-row[data-app-session="{chosen}"] .app-row-name').inner_text()
        page.locator("#app-search").fill(name_c)
        hit = page.evaluate("""() => [...document.querySelectorAll('#app-attention-list .app-session-row, #app-projects .app-session-row')]
            .find((b) => b.getClientRects().length)?.dataset.appSession""")
        assert hit and hit not in (TURN_A, TURN_B), f"前提: 待ちの無い人の名前で先頭に待ちの行が出た: {hit}"
        page.locator("#app-search").press("Enter")
        assert selected(page) == hit and active_of(page) == "app-input" and page.locator("#app-search").input_value() == "", \
            f"検索の Enter で待ちの無い人を選んだのに入力欄にフォーカスしない: {selected(page)} {active_of(page)}"
        print("  ✓ R142-S1-A1a / で検索 → Enter で一致した先頭を選ぶ・待ちがあればカードが先・無ければ入力欄にフォーカス")

        # 6) 答えると 0.7 秒で次の番へ（押した瞬間から測って 0.7 秒より前には動かない）・番の行の外へは進まない・フォーカスを動かさない
        a = aid()
        show(turn_world(world, approvals, [(TURN_A, a, 3), (TURN_B, aid(), 2)]))
        pick_row(TURN_A)
        assert selected(page) == TURN_A and active_of(page) != "app-input", "待ちのある人を一覧で選ぶと入力欄にフォーカスした（カードが先）"
        page.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
        page.evaluate("""(s) => { window.__a1aMove = null; window.__a1aT0 = null;
            addEventListener('pointerdown', () => { window.__a1aT0 = performance.now(); }, { capture: true, once: true });
            const timer = setInterval(() => { if (window.__a1aT0 !== null && window.__office.debug.selected() !== s) {
              window.__a1aMove = performance.now() - window.__a1aT0; clearInterval(timer); } }, 10); }""", TURN_A)
        allow()
        reply = wait_file(approvals / f"{TURN_A}.{a}.reply.json")
        assert reply["behavior"] == "allow" and reply["src"] == "local", reply
        page.wait_for_function("() => window.__a1aMove !== null", timeout=10000)
        moved_ms = page.evaluate("() => window.__a1aMove")
        assert selected(page) == TURN_B and moved_ms >= ADVANCE_MS, f"答えた後の次へ: {selected(page)}・{moved_ms:.0f} ms"
        assert active_of(page) != "app-input", "自動で次へ進んだときに入力欄へフォーカスを移した"
        print(f"  ✓ R142-S1-A1a 答えると {moved_ms:.0f} ms で次の番へ（0.7 秒より前には動かない・番の行の外へ進まない・フォーカスは動かさない）")

        # 7) 本人が動かしていれば奪わない（答えた直後に K で番号 3 へ戻した → 自動の次＝番号 2 へは行かない）
        a = aid()
        show(turn_world(world, approvals, [(TURN_A, a, 3), (TURN_B, aid(), 2), (TURN_D, aid(), 1)]))
        pick_row(TURN_A)
        page.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
        allow()
        page.keyboard.press("k")
        wait_file(approvals / f"{TURN_A}.{a}.reply.json")
        time.sleep(ADVANCE_MS / 1000 + 0.6)
        assert selected(page) == TURN_D, f"本人が K で動かしたのに自動で次へ進んだ: {selected(page)}"

        # 8) 入力欄にフォーカス・下書きがある間は進まず「次の番 1 件［見る］」。答えた直後に打ち始めた文は元の会話に残る
        a = aid()
        show(turn_world(world, approvals, [(TURN_A, a, 3), (TURN_B, aid(), 2)]))
        pick_row(TURN_A)
        page.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
        allow()
        page.locator("#app-input").click()
        page.keyboard.type("あとで見て")
        wait_file(approvals / f"{TURN_A}.{a}.reply.json")
        page.wait_for_selector("#app-answer .app-next-turn", timeout=10000)
        hint = page.locator("#app-answer .app-next-turn").inner_text()
        assert "次の番 1 件" in hint and "見る" in hint, f"止まったときのカードの 1 行が違う: {hint!r}"
        assert selected(page) == TURN_A and page.locator("#app-input").input_value() == "あとで見て", \
            f"入力欄にフォーカスがあるのに進んだ／文が消えた: {selected(page)} {page.locator('#app-input').input_value()!r}"
        page.locator("#app-answer .app-next-turn button").click()
        assert selected(page) == TURN_B and page.locator("#app-input").input_value() == "", \
            f"［見る］で次の番へ行かない／打った文が別の会話の欄に入った: {selected(page)} {page.locator('#app-input').input_value()!r}"
        pick_row(TURN_A)
        assert page.locator("#app-input").input_value() == "あとで見て", "答えた直後に打った文が元の会話の下書きに残らない"
        page.locator("#app-input").fill("")
        a = aid()
        show(turn_world(world, approvals, [(TURN_A, a, 3), (TURN_B, aid(), 2)]))
        pick_row(TURN_A)
        page.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
        page.locator("#app-input").fill("下書きだけ")
        blur()
        allow()
        wait_file(approvals / f"{TURN_A}.{a}.reply.json")
        page.wait_for_selector("#app-answer .app-next-turn", timeout=10000)
        assert selected(page) == TURN_A, "下書きがあるのに自動で次へ進んだ"
        page.locator("#app-input").fill("")
        print("  ✓ R142-S1-A1a 本人が動かしていれば奪わない・入力欄にフォーカス／下書きがある間は進まず「次の番 1 件［見る］」・打ち始めた文は元の会話に残る")

        # 9) 固定時刻（?t=）では答えても進まない（［見る］も出さない）
        fixed = context.new_page()
        fixed.emulate_media(reduced_motion="reduce")
        configure(fixed, world, errors, [])
        fixed.goto(url + "&t=3.2")
        fixed.wait_for_function("window.__office && window.__office.ready", timeout=30000)
        a = aid()
        fixed.evaluate("w => window.__office.inject(w)", turn_world(world, approvals, [(TURN_A, a, 3), (TURN_B, aid(), 2)]))
        fixed.locator(f'#app-attention-list .app-session-row[data-app-session="{TURN_A}"]').click()
        fixed.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
        fixed.locator("#app-answer button[data-answer]").filter(has_text="許可").first.click()
        try:
            wait_file(approvals / f"{TURN_A}.{a}.reply.json")
        except AssertionError as exc:   # 落ちたときは画面の状態を添える（押した後に何が起きたかを切り分ける材料）
            state = fixed.evaluate("""() => ({ toast: document.querySelector('#toast')?.innerText || '',
              tray: [...document.querySelectorAll('#attn button[data-idx]')].map(b => b.textContent),
              sheet: document.querySelector('#sheet')?.hidden === false, selected: __office.debug.selected(),
              card: [...document.querySelectorAll('#app-answer button[data-answer]')].map(b => b.textContent),
              pending: document.querySelector('#app-answer .act-note')?.textContent || '' })""")
            raise AssertionError(f"{exc}（固定時刻のページ: {state}）")
        time.sleep(ADVANCE_MS / 1000 + 0.6)
        assert selected(fixed) == TURN_A and fixed.locator(".app-next-turn").count() == 0, "固定時刻で答えた後に次の番へ進んだ"
        fixed.close()
        print("  ✓ R142-S1-A1a 固定時刻では答えても次の番へ進まない")
    finally:
        page.evaluate("() => { document.querySelector('#a1a-boss-drafts')?.remove(); delete document.documentElement.dataset.bossOpen; }")
        page.unroute("**/api/office*", serve)
    current["w"] = world
    page.evaluate("w => window.__office.inject(w)", world)
    page.locator(f'#app-people .app-session-row[data-app-session="{chosen}"]').click()
    assert selected(page) == chosen and active_of(page) == "app-input", "後片付け: 元の人へ戻れない"
    page.locator("#app-input").fill("")


def check_question_keys(browser, url, world, approvals, errors):
    """R142-S1-A1b は実 reply と送信回数を照合する。Check both the reply file and the number of requests."""
    context = browser.new_context(viewport=VIEWPORT, permissions=["notifications"])
    page = context.new_page()
    empty = turn_world(world, approvals, [])
    current = empty
    labels = ["案A", "案B", "案C", "案D"]
    question = {"tool": "AskUserQuestion", "kind": "question", "title": "どれで進めますか？",
                "options": labels, "qn": 1, "multi": 0, "questions": [{"q": "どれで進めますか？", "options": labels, "multi": 0}]}
    posts = []
    files_before = set(approvals.glob("*.reply.json"))
    seq = 0

    def show(details):
        nonlocal current, seq
        seq += 1
        aid = f"a1b{seq:029x}"
        current = turn_world(world, approvals, [(TURN_A, aid, 3), (TURN_B, "b" * 32, 2)], {TURN_A: details})
        page.evaluate("([w, s]) => { __office.inject(w); if (__office.debug.selected() !== s) __office.debug.select(s); }",
                      [current, TURN_A])
        return aid

    def step(seconds):
        page.evaluate("(t) => __office.debug.step(t)", seconds)

    def quiet(count=0):
        page.wait_for_timeout(200)
        assert len(posts) == count and len(set(approvals.glob("*.reply.json")) - files_before) == count, posts
        assert selected(page) == TURN_A, "数字が一覧の選択を動かした / Digit moved the list selection"
        assert page.evaluate("window.__a1bTrayKeys") == [], "数字が隠しトレイに届いた / Digit reached the tray listener"

    def reply_for(aid, index):
        reply = wait_file(approvals / f"{TURN_A}.{aid}.reply.json")
        assert (reply["askId"], reply["behavior"], reply["message"]) == (aid, "deny", f"選択肢「{labels[index]}」でお願いします。"), reply

    try:
        configure(page, empty, errors, [])
        page.route("**/api/office*", lambda r: r.fulfill(json=current))
        page.on("request", lambda r: posts.append(r.post_data_json) if r.method == "POST"
                and urlparse(r.url).path.startswith(("/api/approval/", "/api/approve/", "/api/instruct")) else None)
        # ヘッドレスの Chromium は許可を与えても Notification.permission が denied のまま（requestPermission だけ granted を返す）
        # ＝通知を偽物に差し替える（許すと permission も granted になる・Bot の節と同じ流儀）
        page.add_init_script("""window.Notification = class {
          static permission = 'default';
          static async requestPermission() { window.Notification.permission = 'granted'; return 'granted'; }
          constructor() {} close() {} };""")
        page.goto(url)
        page.wait_for_function("window.__office?.ready", timeout=30000)
        page.evaluate("""() => {
          window.__a1bTrayKeys = [];
          window.addEventListener('keydown', e => {
            if (/^[1-4]$/.test(e.key) && !e.target.closest?.('input, textarea')) window.__a1bTrayKeys.push(e.key);
          });
        }""")
        hint = page.locator(".app-notify-hint")
        assert not hint.is_visible()
        step(10)
        show(question)
        assert hint.is_visible() and turn_rows(page) == [[TURN_A, "1"], [TURN_B, "2"]]
        assert page.locator("#app-answer kbd").all_text_contents() == ["1", "2", "3", "4"]
        tray_labels = ["1 案A", "2 案B", "3 案C", "4 自由に書く"]
        assert page.locator("#attn button[data-idx]").all_text_contents() == tray_labels
        page.evaluate("document.activeElement.blur()")
        step(10.399)
        page.keyboard.press("2")
        quiet()
        step(11)
        show(question)  # 同じ文・新しい掲示番号。Same wording, new request ID.
        page.keyboard.press("2")
        quiet()

        hint.get_by_role("button").click()
        page.wait_for_function("localStorage.getItem('aioffice.iso.notify') === '1'")
        page.locator("#btn-settings").click()
        assert page.locator("#set-notify").is_checked()
        page.locator("#set-notify").uncheck()
        page.wait_for_function("localStorage.getItem('aioffice.iso.notify') === '0'")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modalwrap", state="hidden")
        current = empty
        page.evaluate("w => __office.inject(w)", current)
        show(question)
        assert not hint.is_visible(), "通知を再び OFF にしても案内は一度だけ / Offer only once"

        step(12)
        for selector in ("#app-search", "#app-input"):
            page.locator(selector).fill("")
            page.locator(selector).press("2")
            assert page.locator(selector).input_value() == "2"
            page.locator(selector).fill("")
        page.evaluate("""() => {
          for (const kind of ['select', 'editable', 'xterm']) {
            const node = document.createElement(kind === 'select' ? 'select' : 'div');
            if (kind === 'editable') node.contentEditable = 'true';
            if (kind === 'xterm') node.className = 'xterm';
            node.tabIndex = 0; document.querySelector('#app-activity-scroll').append(node);
            node.focus(); node.dispatchEvent(new KeyboardEvent('keydown', {key:'2', bubbles:true})); node.remove();
          }
        }""")
        page.locator("#btn-settings").click()
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("2")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modalwrap", state="hidden")
        page.locator("#app-answer button").filter(has_text="自由に書く").click()
        page.wait_for_selector("#sheet")
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("2")
        page.locator("#sheetclose").click()
        page.evaluate("""() => {
          document.activeElement.blur();
          for (const init of [{isComposing:true}, {keyCode:229}, ...Array(10).fill({repeat:true})])
            document.body.dispatchEvent(new KeyboardEvent('keydown', {key:'2', bubbles:true, ...init}));
          document.documentElement.dataset.bossOpen = '1';
        }""")
        page.keyboard.press("2")
        page.evaluate("delete document.documentElement.dataset.bossOpen")
        page.evaluate("__office.debug.setRoomWide(true, {save:false})")
        page.keyboard.press("2")
        page.evaluate("__office.debug.setRoomWide(false, {save:false})")
        page.keyboard.press("2")
        quiet()

        # 許可のカード（Bash の permission）の札と数字は S1-A2 の節（check_allow_keys）が見る
        for fields in ({"qn": 2, "questions": question["questions"] * 2},
                       {"multi": 1, "questions": [{**question["questions"][0], "multi": 1}]},
                       {"tool": "ExitPlanMode", "kind": "permission"}):
            show({**question, **fields})
            step(12 + seq)
            assert page.locator("#app-answer button[data-answer] kbd").count() == 0
            for key in "1234":
                page.keyboard.press(key)
            quiet()
            assert not page.locator("#sheet").is_visible()

        # 下書きで自動移動を止め、数字による選択と区別する。Hold auto-advance with a draft to isolate digit selection.
        aid = show(question)
        page.locator("#app-input").fill("下書き")
        page.locator(f'#app-attention-list [data-app-session="{TURN_A}"]').click()
        step(30)
        hands = Hands()
        hands.press(page.keyboard, "2")
        reply_for(aid, 1)
        check_hands("question", hands.n)
        page.wait_for_selector("#app-answer .app-next-turn")
        quiet(1)
        aid = show(question)
        step(31)
        for _ in range(11):
            page.keyboard.down("4")
        page.keyboard.up("4")
        reply_for(aid, 3)
        quiet(2)
        assert [p["message"] for p in posts] == [f"選択肢「{labels[i]}」でお願いします。" for i in (1, 3)]
        page.reload()
        page.wait_for_function("window.__office?.ready", timeout=30000)
        assert not hint.is_visible()

        cockpit = context.new_page()
        configure(cockpit, current, errors, [])
        cockpit.goto(url.replace("ui=app", "ui=cockpit") + "&t=3.2")
        cockpit.wait_for_function("window.__office?.ready", timeout=30000)
        assert cockpit.locator("#attn button[data-idx]").all_text_contents() == tray_labels
        print("  ✓ R142-S1-A1b 質問の数字・送信件数・4 択・通知の案内 / Question shortcuts, replies, four choices and notification prompt")
    finally:
        context.close()


def check_multi_question(browser, url, world, approvals, errors):
    """R142-S1-B の一枚のカードから一通の回答が届くまでを確かめる。"""
    cases = json.loads((ROOT / "tests/fixtures/answer_text_cases.json").read_text(encoding="utf-8"))
    case = next(c for c in cases if c["name"] == "three-questions")
    questions = case["questions"]
    ask = {"tool": "AskUserQuestion", "kind": "question", "title": questions[0]["q"], "options": questions[0]["options"],
           "questions": questions, "qn": len(questions), "multi": 1}
    old, new = "51b0" * 8, "51b1" * 8
    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    current = turn_world(world, approvals, [])
    posts = []
    before = set(approvals.glob("*.reply.json"))
    groups = page.locator("#app-answer .askq-question")
    chosen = page.locator("#app-answer .askq-option[aria-pressed=true]")
    note = page.locator("#app-answer .askq-note")
    send = page.locator("#app-answer .askq-send")

    def show(aid, minutes=3):
        nonlocal current
        current = turn_world(world, approvals, [(TURN_A, aid, minutes), (TURN_B, "51bb" * 8, 2)],
                             {TURN_A: {**ask, "min": minutes}})
        page.evaluate("w => __office.inject(w)", current)

    def step(seconds):
        page.evaluate("t => __office.debug.step(t)", seconds)

    def no_reply():
        assert not posts and set(approvals.glob("*.reply.json")) == before, posts

    try:
        configure(page, current, errors, [])
        page.route("**/api/office*", lambda r: r.fulfill(json=current))
        page.on("request", lambda r: posts.append((urlparse(r.url).path, r.post_data_json))
                if r.method == "POST" and urlparse(r.url).path.startswith(("/api/approval/", "/api/approve/", "/api/instruct")) else None)
        page.goto(url)
        page.wait_for_function("window.__office?.ready", timeout=30000)
        step(100)
        show(old)
        page.locator(f'#app-attention-list [data-app-session="{TURN_A}"]').click()
        groups.first.scroll_into_view_if_needed()
        step(100.399)
        page.keyboard.press("1")
        assert groups.count() == 3 and chosen.count() == 0 and send.is_disabled()
        step(101)
        for selector in ("#app-input", "#app-search", ".askq-note"):
            field = page.locator(selector)
            field.press("1")
            assert field.input_value() == "1"
            field.fill("")
        page.locator("#btn-settings").click()
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("1")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modalwrap", state="hidden")
        page.evaluate("""() => {
          document.activeElement.blur();
          for (const init of [{repeat:true}, {isComposing:true}, {keyCode:229}])
            document.body.dispatchEvent(new KeyboardEvent('keydown', {key:'1', bubbles:true, ...init}));
          const term = document.createElement('div');
          term.className = 'xterm'; term.tabIndex = 0;
          document.querySelector('#app-activity-scroll').append(term);
          term.focus(); term.dispatchEvent(new KeyboardEvent('keydown', {key:'1', bubbles:true})); term.remove();
          document.documentElement.dataset.bossOpen = '1';
        }""")
        page.keyboard.press("1")
        page.keyboard.press("w")
        assert chosen.count() == 0 and send.is_disabled() and not note.evaluate("n => n === document.activeElement")
        page.evaluate("delete document.documentElement.dataset.bossOpen")
        no_reply()

        step(102)
        groups.first.get_by_role("button").nth(1).click()
        assert groups.nth(1).get_attribute("aria-current") == "step" and send.is_disabled()
        page.keyboard.press("w")
        assert note.evaluate("n => n === document.activeElement")
        note.fill("選びかけ")
        page.evaluate("window.__s1bBox = document.querySelector('#app-answer')")
        show(old, minutes=4)
        assert page.evaluate("window.__s1bBox !== document.querySelector('#app-answer')")
        assert chosen.count() == 1 and note.input_value() == "選びかけ" and note.evaluate("n => n === document.activeElement")
        note.evaluate("n => n.blur()")
        page.keyboard.press("j")
        assert selected(page) == TURN_B and groups.count() == 0
        step(103)
        for key in "1234":
            page.keyboard.press(key)
        assert selected(page) == TURN_B
        no_reply()
        page.keyboard.press("k")
        assert selected(page) == TURN_A and chosen.count() == 1 and note.input_value() == "選びかけ"
        assert groups.nth(1).get_attribute("aria-current") == "step"
        show(new)
        assert chosen.count() == 0 and note.input_value() == "" and send.is_disabled()
        assert groups.first.get_attribute("aria-current") == "step"
        page.keyboard.press("2")
        assert chosen.count() == 0

        step(104)
        page.keyboard.press("1")
        page.keyboard.press("Enter")
        assert groups.nth(1).get_attribute("aria-current") == "step" and send.is_disabled()
        for key in ("3", "1", "3", "3", "Enter", "Backspace"):
            page.keyboard.press(key)
        assert groups.nth(1).get_attribute("aria-current") == "step" and chosen.count() == 3
        page.keyboard.press("Enter")
        assert groups.nth(2).get_attribute("aria-current") == "step" and send.is_disabled()
        no_reply()
        page.keyboard.press("2")
        assert send.is_enabled() and send.evaluate("b => b === document.activeElement")
        page.evaluate("document.documentElement.dataset.bossOpen = '1'")
        page.keyboard.press("Enter")
        page.evaluate("delete document.documentElement.dataset.bossOpen")
        page.keyboard.press("w")
        note.fill("🍃" * 2001)
        assert send.is_disabled() and "2000" in page.locator(".askq-status").inner_text()
        note.press("Enter")
        no_reply()
        note.fill(case["note"])
        note.press("Tab")
        assert send.evaluate("b => b === document.activeElement")
        page.evaluate("""sid => addEventListener('keydown', () => {
            const start = performance.now();
            const observer = new MutationObserver(() => {
              if (__office.debug.selected() === sid) {
                window.__s1bMovedMs = performance.now() - start;
                observer.disconnect();
              }
            });
            observer.observe(document.querySelector('#app-title'), {childList:true});
          }, {capture:true, once:true})""", TURN_B)
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
        reply_path = approvals / f"{TURN_A}.{new}.reply.json"
        reply = wait_file(reply_path)
        page.wait_for_function("Number.isFinite(window.__s1bMovedMs)", timeout=10000)
        assert selected(page) == TURN_B and page.evaluate("window.__s1bMovedMs") >= ADVANCE_MS
        assert posts == [("/api/approval/reply", {"session": TURN_A, "askId": new, "behavior": "deny", "message": case["text"]})], posts
        assert set(approvals.glob("*.reply.json")) - before == {reply_path}
        # 送信本文の改行は上で照合し、実ファイルはサーバーが空白を畳んだ文と照合する。
        assert (reply["behavior"], reply["askId"], reply["message"]) == ("deny", new, " ".join(case["text"].split())), reply
        assert "updatedInput" not in reply and "updatedPermissions" not in reply
        print("  ✓ R142-S1-B 全問の選択・補足・再描画・掲示交代・キーの保護・実回答一通と次の番への移動")
    finally:
        context.close()


# ── R142-S1-A2: 許可の数字キー ────────────────────────────────────────────────────────────
# 本人の裁定（2026-11-20）: 全部 1 キー（危ない種類はカードに朱の 1 行）・種類が分からない掲示だけ 1 を 2 回・⚙ に「危ない種類は 2 回」「オフ」。
# 答えを出す道は中央のカードの 1 本（answerFromCenter → 隠しトレイのボタン → send.js の allow）だけ。計画 ~/.claude/plans/r142-gap.md の
# S1-A2 の完了条件（押し間違いの手当て①〜⑧）を、本物の daemon の回答ファイル・送信の本文・計器・隠しトレイの受け口で照合する。
A2_REVIEW = {"title": "npm test", "level": "review", "tags": ["script"]}
A2_MAC = {"title": "rm -rf build", "level": "mac", "tags": ["delete", "network-send"]}
A2_UNJUDGED = {"title": "sh ./tool.sh", "level": "unjudged", "tags": ["unreadable"]}
A2_REFUSE = "この操作は許可しません。別の方法で進めてください。"


def check_allow_keys(browser, url, world, approvals, errors):
    """R142-S1-A2: 許可のカードの 1＝許可・n＝許可しない・w＝入力欄。時計は __office.debug.step で進める（0.4 秒・5 秒の境目を決まった値で見る）。"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    st = {"w": turn_world(world, approvals, []), "seq": 0, "t": 20.0}
    posts, funnel = [], []
    before = set(approvals.glob("*.reply.json"))
    funnel_file = approvals.parent / "office_funnel.jsonl"
    other = "b2" * 16                                  # 2 人目（段の無い許可）＝隠しトレイの先頭は答えた人とは限らない

    def world_with(aid, details):
        return turn_world(world, approvals, [(TURN_A, aid, 3), (TURN_B, other, 2)], {TURN_A: details})

    def at(offset):
        """時計を「いまのカードを出した時刻＋offset 秒」へ（clock.js の setTime・見出しの描き直しでカードの見え始めも拾う）。"""
        page.evaluate("(t) => __office.debug.step(t)", st["t"] + offset)

    def show(details):
        st["seq"] += 1
        aid = f"a2{st['seq']:030x}"
        st["w"] = world_with(aid, details)
        # 返す world を先に替え、替える前に受け付けた /api/office の取り直し（古い world）が届き終わってから注入する
        #＝注入の直後に古い world で上書きされてカードが消える揺れを作らない（S1-A2 の変異の回で 1 回踏んだ）
        page.wait_for_timeout(150)
        page.evaluate("([w, s]) => { __office.inject(w); __office.debug.select(s); document.activeElement?.blur(); }", [st["w"], TURN_A])
        return aid

    def card(details, settle=True):
        """新しい掲示を中央に出す（時刻 t）。settle なら t＋1 秒へ進める（0.4 秒の守りの外）。"""
        st["t"] += 20
        at(0)
        aid = show(details)
        at(1 if settle else 0)
        return aid

    def arrive(details):
        """選び直さずに、いま見ている会話へ新しい掲示だけを届ける（一覧の選び直しは列を一番下へ動かすので、届き方を見る節では使わない）。"""
        st["seq"] += 1
        st["t"] += 20
        at(0)
        aid = f"a2{st['seq']:030x}"
        # 待っているのはこの会話だけ＝答えた後の「次の番へ」（0.7 秒・本物の時計）が別の人へ移らない
        st["w"] = turn_world(world, approvals, [(TURN_A, aid, 3)], {TURN_A: details})
        page.wait_for_timeout(150)
        page.evaluate("(w) => { __office.inject(w); document.activeElement?.blur(); }", st["w"])
        at(1)
        page.wait_for_function(f"() => document.querySelector('#app-answer button[data-answer]') && window.__office.debug.pollMs", timeout=10000)
        return aid

    def quiet(count, why):
        page.wait_for_timeout(250)
        made = set(approvals.glob("*.reply.json")) - before
        assert len(posts) == count and len(made) == count, f"{why}: 送信 {posts}・回答 {sorted(p.name for p in made)}"
        assert page.evaluate("window.__a2Tray") == [], f"{why}: 数字が隠しトレイの受け口（窓の bubble）へ届いた"

    def reply_of(aid, count, why, via, behavior="allow"):
        reply = wait_file(approvals / f"{TURN_A}.{aid}.reply.json")
        assert (reply["askId"], reply["behavior"], reply["src"], reply.get("via")) == (aid, behavior, "local", via), f"{why}: {reply}"
        assert "updatedInput" not in reply and "updatedPermissions" not in reply, f"{why}: {reply}"
        quiet(count, why)
        return reply

    def funnel_has(rec, why):
        deadline = time.monotonic() + 5
        while rec not in funnel and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert rec in funnel, f"{why}: {funnel[-6:]}"

    def hold_down(key, times=11):
        for _ in range(times):                           # 1 回目＋押しっぱなしの repeat 10 回
            page.keyboard.down(key)
        page.keyboard.up(key)

    def set_mode(label, want):
        page.locator("#btn-settings").click()
        row = page.locator('#modal [data-setting="allowKey"]')
        row.get_by_role("button", name=label, exact=True).click()
        assert page.evaluate("() => localStorage.getItem('aioffice.app.allowKey')") == want, f"⚙ の保存が {want} にならない"
        page.keyboard.press("Escape")
        page.wait_for_selector("#modalwrap", state="hidden")

    keycaps = page.locator("#app-answer button[data-answer] kbd")
    risk = page.locator("#app-answer .app-allow-risk")
    unknown = page.locator("#app-answer .app-allow-unknown")
    line = page.locator("#app-answer .app-allow-key")
    offers = lambda: page.evaluate("window.__a2Offers")  # noqa: E731
    try:
        configure(page, st["w"], errors, [])
        page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
        page.route("**/api/office*", lambda r: r.fulfill(json=st["w"]))

        def on_request(r):
            if r.method != "POST":
                return
            path = urlparse(r.url).path
            if path.startswith(("/api/approval/", "/api/approve/", "/api/instruct")):
                posts.append(r.post_data_json)
            elif path == "/api/funnel":
                funnel.append(r.post_data_json)
        page.on("request", on_request)
        page.goto(url)
        page.wait_for_function("window.__office?.ready", timeout=30000)
        # SSE がつながった時の取り直し（間隔を 15 秒へ）を済ませてから始める（つながらない環境は 3 秒の取り直しのまま進む）
        try:
            page.wait_for_function("() => window.__office.debug.pollMs === 15000", timeout=10000)
        except PlaywrightTimeout:
            pass
        page.wait_for_timeout(300)
        # 隠しトレイの受け口（窓の bubble の keydown）へ数字が届いたら記録する・「取り違えた」のトーストを出た瞬間に控える（3 秒で消える）
        page.evaluate("""() => {
          window.__a2Tray = [];
          window.addEventListener('keydown', (e) => {
            if (/^[1-9]$/.test(e.key) && !e.target.closest?.('input, textarea')) window.__a2Tray.push(e.key);
          });
          window.__a2Offers = []; window.__a2Click = false;
          new MutationObserver((records) => { for (const r of records) for (const n of r.addedNodes) {
            const b = n.querySelector?.('.tmsg-act');
            if (!b) continue;
            window.__a2Offers.push(n.textContent);
            if (window.__a2Click) { window.__a2Click = false; b.click(); }
          } }).observe(document.querySelector('#toast'), { childList: true });
        }""")
        sent = 0

        # 0) 出荷時はオフ（本人の裁定 2026-11-21）: 何も選んでいない間は、許可のカードに札が出ず、1・n・w は何も起こさない
        #    （危ない種類の朱の 1 行は出す・クリックは今までどおり）。設定で選ぶと効く＝この先は「全部 1 キー」を選んだ状態で見る
        assert page.evaluate("() => localStorage.getItem('aioffice.app.allowKey')") is None
        card(A2_MAC)
        assert risk.is_visible() and keycaps.count() == 0 and page.locator("#app-answer [aria-keyshortcuts]").count() == 0, \
            "出荷時（何も選んでいない）なのに許可のカードに札が出た"
        for key in ("1", "n", "w", "1"):
            page.keyboard.press(key)
        quiet(sent, "出荷時（オフ）の 1・n・w")
        assert active_of(page) != "app-input", "出荷時（オフ）で w が入力欄へ移った"
        set_mode("全部 1 キー", "all")

        # 1) 全部 1 キー: review は 1 回で通る（via app-key・手数 1）。札は 1・N・W・段の 1 行は出さない。
        #    表示から 0.4 秒以内は 0 件・2／3／4 は何も起こさない（拒否も常時許可も自由に書くも）。最初の 20 回は「取り違えた」を添える
        aid = card(A2_REVIEW, settle=False)
        assert keycaps.all_text_contents() == ["1", "N", "W"], f"許可のカードの札が違う: {keycaps.all_text_contents()}"
        assert page.locator("#app-answer [aria-keyshortcuts]").evaluate_all(
            "bs => bs.map(b => b.getAttribute('aria-keyshortcuts'))") == ["1", "n", "w"]
        assert risk.count() == 0 and unknown.count() == 0 and line.count() == 0, "review のカードに段の 1 行・2 回押しの札が出た"
        at(0.399)
        page.keyboard.press("1")
        page.keyboard.press("n")
        quiet(sent, "表示から 0.399 秒の 1・n")
        at(1)
        for key in "234":
            page.keyboard.press(key)
        quiet(sent, "2・3・4")
        assert selected(page) == TURN_A and not page.locator("#sheet").is_visible() and active_of(page) != "app-input", \
            "2・3・4 で選択・シート・入力欄が動いた"
        hands = Hands()
        hands.press(page.keyboard, "1")
        sent += 1
        reply_of(aid, sent, "review の 1", "app-key")
        hands_permission = check_hands("permission", hands.n)
        page.wait_for_function("() => window.__a2Offers.length === 1", timeout=10000)
        assert "取り違えた" in offers()[0], offers()

        # 2) 危ない種類（mac）: 朱の 1 行と理由の札（ask.tags を言葉で）・左の帯は使わない・既定は 1 回で通る・「取り違えた」はいつも
        aid = card(A2_MAC)
        text = risk.inner_text()
        assert risk.is_visible() and "危ない種類の操作です" in text and "削除・中身を消す操作" in text and "外へ送る操作" in text, text
        assert risk.locator(".app-allow-tag").count() == 2, "理由の札が ask.tags の数と違う"
        assert risk.evaluate("e => getComputedStyle(e).color") == "rgb(194, 65, 12)", "危ない種類の 1 行が朱でない"
        assert line.count() == 0 and keycaps.all_text_contents() == ["1", "N", "W"], "既定（全部 1 キー）の mac に 2 回押しの札が出た"
        computed_design(page)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "mac の 1（既定）", "app-key")
        page.wait_for_function("() => window.__a2Offers.length === 2", timeout=10000)

        # 3) 段が無い掲示（旧 hook の形）: 1 回目は 0 件で札が「もう一度 1 で許可（5 秒以内）」・5 秒以内の 2 回目で 1 件（via app-armed・手数 2）
        aid = card({"title": "sh ./tool.sh"})
        assert unknown.is_visible() and "種類が分からない操作です" in unknown.inner_text(), "段の無い掲示に「種類が分からない」の 1 行が無い"
        hands = Hands()
        hands.press(page.keyboard, "1")
        quiet(sent, "段の無い掲示の 1 回目")         # 札（1 を 2 回）を見る前に送信 0 件を見る＝1 回で通す変異は送信で赤になる
        assert line.count() == 1 and line.inner_text() == "もう一度 1 で許可（5 秒以内）" \
            and "is-armed" in (line.get_attribute("class") or ""), "段の無い掲示の 1 回目で「もう一度」の札にならない"
        at(5.9)                                          # 1 回目（＋1 秒）から 4.9 秒
        hands.press(page.keyboard, "1")
        sent += 1
        reply_of(aid, sent, "段の無い掲示の 2 回目", "app-armed")
        hands_twice = check_hands("permission_twice", hands.n)

        # 4) unjudged（判定できなかった形）: 6 秒後の 2 回目は 0 件（札は元へ戻り、押すと 1 回目からやり直し）・やり直した 2 回目で 1 件
        aid = card(A2_UNJUDGED)
        assert "読めない入力" in unknown.inner_text(), f"unjudged の理由の札が無い: {unknown.inner_text()}"
        assert line.count() == 1 and line.inner_text() == "1 を 2 回押すと許可します", "種類が分からない掲示に 2 回押しの札が無い"
        page.keyboard.press("1")
        quiet(sent, "unjudged の 1 回目")
        at(7)                                            # 1 回目から 6 秒
        assert line.inner_text() == "1 を 2 回押すと許可します", "5 秒を過ぎても「もう一度」の札のまま"
        page.keyboard.press("1")
        quiet(sent, "6 秒後の 2 回目")
        assert line.inner_text() == "もう一度 1 で許可（5 秒以内）", "6 秒後の 1 で 1 回目からやり直さない"
        at(8)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "やり直した 2 回目", "app-armed")
        card({"title": "npm test", "level": "bogus"})    # 表に無い段も「種類が分からない」
        page.keyboard.press("1")
        quiet(sent, "表に無い段の 1 回目")
        assert line.inner_text() == "もう一度 1 で許可（5 秒以内）"
        # 1 回目は掲示（askId）に縛る: 同じ会話の掲示が替われば、5 秒以内でも前の 1 回目を引き継がない（新しい掲示の 1 回目になる）
        show(A2_UNJUDGED)
        assert line.inner_text() == "1 を 2 回押すと許可します", "替わった掲示に前の掲示の「もう一度」の札が残った"
        at(1.5)
        page.keyboard.press("1")
        quiet(sent, "掲示が替わった後の 1（前の掲示の 1 回目を引き継がない）")
        assert line.inner_text() == "もう一度 1 で許可（5 秒以内）"

        # 5) 押しっぱなし（repeat 10 回）: review は 1 件だけ・段不明は 0 件
        aid = card(A2_REVIEW)
        hold_down("1")
        sent += 1
        reply_of(aid, sent, "review の押しっぱなし", "app-key")
        page.wait_for_timeout(300)
        quiet(sent, "review の押しっぱなし（2 件目）")
        card({"title": "sh ./tool.sh"})
        hold_down("1")
        quiet(sent, "段不明の押しっぱなし")

        # 6) n＝許可しない（deny＋定型の文・via app-key）・w＝入力欄へ（字は入らない・何も送らない）
        aid = card(A2_REVIEW)
        page.keyboard.press("n")
        sent += 1
        assert reply_of(aid, sent, "n", "app-key", behavior="deny")["message"] == A2_REFUSE
        card(A2_REVIEW)
        page.keyboard.press("w")
        assert active_of(page) == "app-input" and page.locator("#app-input").input_value() == "", "w で入力欄へ移らない・字が入った"
        quiet(sent, "w")
        page.evaluate("() => document.activeElement?.blur()")

        # 7) 効かない所: 入力欄・検索欄・select・contenteditable・端末（xterm）・モーダル・シート・部屋を大きく開いた間・変換中・報告パネルの旗。
        #    覆う面を閉じた後は 0.4 秒を数え直す＝変換中と旗は静止したカードで見る（0 件が 0.4 秒の守りのおかげにならない）
        aid = card(A2_REVIEW)
        for selector in ("#app-search", "#app-input"):
            page.locator(selector).fill("")
            page.locator(selector).press("1")
            assert page.locator(selector).input_value() == "1", selector
            page.locator(selector).fill("")
        page.evaluate("""() => {
          for (const kind of ['select', 'editable', 'xterm']) {
            const node = document.createElement(kind === 'select' ? 'select' : 'div');
            if (kind === 'editable') node.contentEditable = 'true';
            if (kind === 'xterm') node.className = 'xterm';
            node.tabIndex = 0; document.querySelector('#app-activity-scroll').append(node);
            node.focus(); node.dispatchEvent(new KeyboardEvent('keydown', { key: '1', bubbles: true, cancelable: true })); node.remove();
          }
        }""")
        page.locator("#btn-settings").click()
        page.wait_for_function("() => !document.querySelector('#modalwrap').hidden", timeout=5000)
        page.evaluate("() => document.activeElement?.blur()")
        page.keyboard.press("1")
        page.keyboard.press("n")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modalwrap", state="hidden")
        page.locator("#app-answer button[data-answer]").filter(has_text="自由に書く").click()
        page.wait_for_function("() => !document.querySelector('#sheet').hidden", timeout=5000)
        page.evaluate("() => document.activeElement?.blur()")
        page.keyboard.press("1")
        page.keyboard.press("n")
        page.locator("#sheetclose").click()
        page.wait_for_function("() => document.querySelector('#sheet').hidden", timeout=5000)
        page.evaluate("() => window.__office.debug.setRoomWide(true, { save: false })")
        page.keyboard.press("1")
        page.keyboard.press("n")
        page.evaluate("() => window.__office.debug.setRoomWide(false, { save: false })")
        at(2)
        page.evaluate("""() => {
          document.activeElement?.blur();
          const fire = (init) => { const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
            if (init.keyCode && e.keyCode !== init.keyCode) Object.defineProperty(e, 'keyCode', { get: () => init.keyCode });
            document.body.dispatchEvent(e); };
          for (const key of ['1', 'n']) { fire({ key, isComposing: true }); fire({ key, keyCode: 229 }); }
          document.documentElement.dataset.bossOpen = '1';
        }""")
        page.keyboard.press("1")
        page.keyboard.press("n")
        page.evaluate("() => { delete document.documentElement.dataset.bossOpen; }")
        quiet(sent, "効かない所（許可も拒否も）")
        page.keyboard.press("1")                         # 覆う面（報告の旗）を閉じた直後＝許可のカードは見え始めを数え直すので 0 件
        quiet(sent, "覆う面を閉じた直後の 1")
        at(3)
        page.keyboard.press("1")                         # 同じカードに守りの外から 1 回＝ここまでの 0 件はカードが死んでいたからではない
        sent += 1
        reply_of(aid, sent, "効かない所の後の 1", "app-key")

        # 8) 掲示が替わった直後（同じ文・新しい askId）は 0.4 秒たつまで 0 件（許可も拒否も）
        card(A2_REVIEW)
        show(A2_REVIEW)
        page.keyboard.press("1")
        page.keyboard.press("n")
        quiet(sent, "掲示が替わった直後の 1・n")

        # 9) 表示と違う askId（押した瞬間に中央の描き直しが間に合っていない＝押している間に届いた新しい掲示）: 送らずに知らせる
        old = card(A2_REVIEW)
        st["seq"] += 1
        fresh = f"a2{st['seq']:030x}"
        st["w"] = world_with(fresh, A2_REVIEW)
        toast = page.evaluate("""(w) => {
          document.activeElement?.blur();
          const host = document.querySelector('#app-activity');
          host.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }));
          window.__office.inject(w);
          window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }));
          document.body.dispatchEvent(new KeyboardEvent('keydown', { key: '1', bubbles: true, cancelable: true }));
          return document.querySelector('#toast').innerText;
        }""", st["w"])
        quiet(sent, "表示と違う askId")                  # 送らない（知らせの文より先に見る＝送る変異は送信で赤になる）
        assert "表示の後で要求が替わりました" in toast, f"表示と違う askId で知らせない: {toast!r}"
        assert not (approvals / f"{TURN_A}.{fresh}.reply.json").exists() and not (approvals / f"{TURN_A}.{old}.reply.json").exists()

        # 10) 計画の承認（ExitPlanMode）は数字の対象にしない・クリックの許可は via app-click
        aid = card({"tool": "ExitPlanMode", "title": "計画の確認"})
        assert keycaps.count() == 0, "計画の承認に札が出た"
        for key in ("1", "2", "n", "w"):
            page.keyboard.press(key)
        quiet(sent, "計画の承認")
        assert active_of(page) != "app-input", "計画の承認で w が入力欄へ移った"
        # 札の無いカードもクリックまでの時間を計器へ送る（見え始めの記録はキーの有無と別・別モデルの見直し low）
        at(2)
        page.locator("#app-answer button[data-answer]").first.click()
        sent += 1
        reply_of(aid, sent, "計画の承認のクリック", "app-click")
        funnel_has({"ev": "click", "ms": 2000}, "札の無いカードのクリックが計器に載らない")
        aid = card(A2_REVIEW)
        page.locator("#app-answer button[data-answer]").filter(has_text="許可する").first.click()
        sent += 1
        reply_of(aid, sent, "クリックの許可", "app-click")

        # 10b) 画面が見えていない間（別のタブ・隠れた窓）に届いたカード: 戻った直後の 1・n は 0 件（見えた時から 0.4 秒を数え直す）・
        #      0.4 秒たてば通る（別モデルの見直し 2026-11-21 high＝見る前の 1 で危ない種類を通さない）
        page.evaluate("""() => {
          Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        aid = card(A2_MAC)                               # 隠れている間に届いて 1 秒たった
        page.evaluate("() => { delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); }")
        page.keyboard.press("1")
        page.keyboard.press("n")
        quiet(sent, "隠れている間に届いたカードへ、戻った直後の 1・n")
        at(1.5)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "戻って 0.4 秒より後の 1", "app-key")

        # 10c) 返事待ちの間の押下は、先に出した答えの控えを上書きしない: 1 の返事を止めている間に n を押しても拒否は出ず、
        #      届いた許可に「取り違えた」が添う（別モデルの見直し medium）
        held, shown = [], len(offers())

        def hold_reply(route):
            held.append(route)
        aid = card(A2_MAC)
        page.route("**/api/approval/reply*", hold_reply)
        page.keyboard.press("1")
        deadline = time.monotonic() + 10
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert held, "許可の POST を止められなかった"
        page.keyboard.press("n")
        page.wait_for_timeout(150)
        # 返事待ちの間に別の会話（段の無い許可）のカードを押しても、隠しトレイを作り直して控えを上書きしない・送らない・シートも開かない
        page.evaluate("s => window.__office.debug.select(s)", TURN_B)
        page.locator("#app-answer button[data-answer]").filter(has_text="許可する").first.click()
        page.wait_for_timeout(150)
        assert len(posts) == sent + 1 and not page.locator("#sheet").is_visible(), f"返事待ちの間に別の会話の答えを出した・シートを開いた: {posts[sent:]}"
        page.evaluate("s => window.__office.debug.select(s)", TURN_A)
        page.unroute("**/api/approval/reply*", hold_reply)
        held[0].continue_()
        sent += 1
        reply_of(aid, sent, "返事待ちの間の n と別の会話のクリック（どちらも出ない）", "app-key")
        page.wait_for_function(f"() => window.__a2Offers.length === {shown + 1}", timeout=10000)

        # 10c') 見えていない許可のカードは数えない（別モデルの見直し 2 回目の high）: カードの端だけが見えている間の 1 は 0 件・
        #       全体が見える所へ戻した直後も 0 件（見えた時から 0.4 秒）・その後の 1 で通る
        aid = card(A2_MAC)
        page.evaluate("""() => {
          const scroll = document.querySelector('#app-activity-scroll'), box = document.querySelector('#app-answer');
          const pad = document.createElement('div');
          pad.id = 'a2-pad'; pad.style.height = '3000px';
          scroll.append(pad);                              // 会話の中身（#app-activity）の外＝描き直しの判定に掛からない
          scroll.scrollTop += box.getBoundingClientRect().bottom - scroll.getBoundingClientRect().top - 6;   // 下の端の 6px だけ残す
        }""")
        page.wait_for_timeout(120)
        cut = page.evaluate("""() => { const b = document.querySelector('#app-answer').getBoundingClientRect(),
          v = document.querySelector('#app-activity-scroll').getBoundingClientRect(); return [b.top < v.top, b.bottom > v.top]; }""")
        assert cut == [True, True], f"カードの端だけが見えている形を作れていない: {cut}"
        page.keyboard.press("1")                         # 時計は進めない（カードは 1 秒前から出ている＝0 件は 0.4 秒の守りのおかげではない）
        quiet(sent, "カードの端だけが見えている間の 1")
        page.evaluate("() => { document.querySelector('#a2-pad').remove(); document.querySelector('#app-answer').scrollIntoView({ block: 'end' }); }")
        page.wait_for_timeout(120)
        page.keyboard.press("1")
        quiet(sent, "全体が見える所へ戻した直後の 1")
        at(2)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "全体が見えて 0.4 秒より後の 1", "app-key")
        # 長い会話の一番下を見ている時に届いた許可のカードは、全体が見える所へ付いて行く（列の下に隠れて「1 が効かない」を作らない）・
        # 上を読んでいる間に届いたカードでは動かさない（数字も効かない）
        page.evaluate("""() => {
          const scroll = document.querySelector('#app-activity-scroll'), pad = document.createElement('div');
          pad.id = 'a2-long'; pad.style.height = '4000px';
          scroll.prepend(pad);
          scroll.scrollTop = scroll.scrollHeight;
        }""")
        whole = """() => { const b = document.querySelector('#app-answer').getBoundingClientRect(),
          v = document.querySelector('#app-activity-scroll').getBoundingClientRect(); return b.top >= v.top - 1 && b.bottom <= v.bottom + 1; }"""
        aid = arrive(A2_MAC)
        assert page.evaluate(whole), "一番下を見ている時に届いた許可のカードが列に収まっていない"
        # 直前の答えの知らせ（配達・「取り違えた」＝2.6〜3 秒）が出ている間でも、一番下のカードに重ならない（知らせは列の上に出す）
        notes = page.evaluate("""() => { const b = document.querySelector('#app-answer').getBoundingClientRect();
          return [...document.querySelector('#toast').children].map((n) => n.getBoundingClientRect())
            .map((r) => r.left < b.right && r.right > b.left && r.top < b.bottom && r.bottom > b.top); }""")
        assert notes and not any(notes), f"答えた直後の知らせが、一番下に届いた次のカードに重なった（知らせ {len(notes)} 件）: {notes}"
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "長い会話の一番下で届いたカードの 1", "app-key")
        page.evaluate("() => { document.querySelector('#app-activity-scroll').scrollTop = 1000; }")
        page.wait_for_timeout(120)
        arrive(A2_REVIEW)
        assert page.evaluate("() => document.querySelector('#app-activity-scroll').scrollTop") == 1000, "上を読んでいる間に届いたカードで列が動いた"
        page.keyboard.press("1")
        quiet(sent, "上を読んでいる間に届いた（見えていない）カードの 1")
        page.evaluate("() => document.querySelector('#a2-long').remove()")
        # シートの後ろで届いた許可のカード: シートを閉じた直後の 1 は 0 件（閉じた時から 0.4 秒）・その後の 1 で通る
        card(A2_REVIEW)
        page.locator("#app-answer button[data-answer]").filter(has_text="自由に書く").click()
        page.wait_for_function("() => !document.querySelector('#sheet').hidden", timeout=5000)
        st["t"] += 20
        at(0)
        aid = show(A2_MAC)                               # シートが開いている間に届く
        at(5)
        assert page.locator("#sheet").is_visible(), "シートが開いたままになっていない（この節はシートの後ろで届くカードを見る）"
        page.locator("#sheetclose").click()
        page.wait_for_function("() => document.querySelector('#sheet').hidden", timeout=5000)
        page.evaluate("() => document.activeElement?.blur()")
        page.keyboard.press("1")
        quiet(sent, "シートの後ろで届いたカードへ、閉じた直後の 1")
        at(6)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "シートを閉じて 0.4 秒より後の 1", "app-key")

        # 10c'') 別のアプリの窓が前にある間に届いたカード（タブは見えたまま＝document.hidden は偽）: その間の 1 も、戻った直後の 1・n も
        #        0 件（戻った時から 0.4 秒を数え直す）・その後の 1 で通る（見直し 3 回目 high）
        page.evaluate("""() => {
          Object.defineProperty(document, 'hasFocus', { configurable: true, value: () => false });
          window.dispatchEvent(new Event('blur'));
        }""")
        aid = card(A2_MAC)
        page.keyboard.press("1")
        quiet(sent, "別のアプリの窓が前にある間の 1")
        page.evaluate("() => { delete document.hasFocus; window.dispatchEvent(new Event('focus')); }")
        page.keyboard.press("1")
        page.keyboard.press("n")
        quiet(sent, "別のアプリから戻った直後の 1・n")
        at(1.5)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "戻って 0.4 秒より後の 1（窓のフォーカス）", "app-key")
        # 知らせがカードに重なっている間の 1 は 0 件・消えた直後も 0 件（消えた時から 0.4 秒）・その後の 1 で通る（見直し 3 回目 high）
        page.wait_for_function("() => !document.querySelector('#toast').children.length", timeout=10000)
        aid = card(A2_MAC)
        page.evaluate("""() => {
          const b = document.querySelector('#app-answer').getBoundingClientRect(), host = document.querySelector('#toast');
          const note = document.createElement('div');
          note.className = 'tmsg'; note.id = 'a2-note'; note.textContent = '重なる知らせ';
          Object.assign(note.style, { position: 'fixed', left: `${b.left + 8}px`, top: `${b.top + 8}px`, width: '200px', height: '28px' });
          host.hidden = false; host.append(note);
        }""")
        page.keyboard.press("1")
        quiet(sent, "知らせがカードに重なっている間の 1")
        page.evaluate("""() => { const host = document.querySelector('#toast');
          document.querySelector('#a2-note').remove(); if (!host.children.length) host.hidden = true; }""")
        page.keyboard.press("1")
        quiet(sent, "重なっていた知らせが消えた直後の 1")
        at(2)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "知らせが消えて 0.4 秒より後の 1", "app-key")
        # 前の答えの返事待ちの間は、段の分からないカードの 1 を 2 回押しの 1 回目に数えない（見直し 3 回目 medium）:
        # 返事が届いた後の最初の 1 は 1 回目（札が「もう一度」になるだけ・0 件）
        held2 = []

        def hold_reply2(route):
            held2.append(route)

        aid = card(A2_REVIEW)
        page.route("**/api/approval/reply*", hold_reply2)
        page.keyboard.press("1")
        deadline = time.monotonic() + 10
        while not held2 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert held2, "許可の POST を止められなかった（2 回押しの節）"
        page.evaluate("s => window.__office.debug.select(s)", TURN_B)       # 段の無い許可（2 回押し）の会話へ
        page.evaluate("() => document.activeElement?.blur()")
        at(3)
        armed_before = sum(1 for f in funnel if f.get("ev") == "armed")
        page.keyboard.press("1")                                            # 返事待ちの間の 1＝1 回目に数えない
        page.wait_for_timeout(150)
        assert "is-armed" not in (line.get_attribute("class") or ""), "返事待ちの間の 1 で 2 回押しの印が立った"
        assert sum(1 for f in funnel if f.get("ev") == "armed") == armed_before, "返事待ちの間の 1 を計器に数えた"
        page.unroute("**/api/approval/reply*", hold_reply2)
        held2[0].continue_()
        sent += 1
        reply_of(aid, sent, "2 回押しの節の先の許可", "app-key")
        at(4)
        page.keyboard.press("1")                                            # 返事が届いた後の最初の 1＝1 回目（送らない）
        quiet(sent, "返事が届いた後の最初の 1（1 回目）")
        assert line.inner_text() == "もう一度 1 で許可（5 秒以内）", "返事が届いた後の 1 が 1 回目にならない"
        page.evaluate("s => window.__office.debug.select(s)", TURN_A)

        # 10d) 札に出した回数と今の設定が違う（別の窓で ⚙ を変えた直後）: その押下では送らず、札を今の決まりに描き直す（別モデルの見直し medium）
        set_mode("危ない種類は 2 回", "danger2")
        aid = card(A2_MAC)
        assert line.inner_text() == "1 を 2 回押すと許可します"
        page.evaluate("""() => {
          localStorage.setItem('aioffice.app.allowKey', 'all');      // 別の窓が「全部 1 キー」へ変えた
          document.body.dispatchEvent(new KeyboardEvent('keydown', { key: '1', bubbles: true, cancelable: true }));
        }""")
        quiet(sent, "札は 2 回押しのまま・設定が 1 回になった直後の 1")
        assert line.count() == 0, "設定が変わった後も 2 回押しの札が残った"
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "描き直した後の 1", "app-key")

        # 10e) askId に縛れない旧い掲示（askId が無い）の許可のカード: 札を出さない・キーは効かない（別モデルの見直し low）
        st["seq"] += 1
        st["t"] += 20
        at(0)
        legacy = world_with(f"a2{st['seq']:030x}", A2_REVIEW)
        for r in [*legacy["roster"], *legacy.get("employees", []), *(b for g in legacy["roster"] for b in (g.get("sessions") or []))]:
            if r.get("session") == TURN_A:
                r["ask"]["askId"] = None
        st["w"] = legacy
        page.wait_for_timeout(150)
        page.evaluate("([w, s]) => { __office.inject(w); __office.debug.select(s); document.activeElement?.blur(); }", [legacy, TURN_A])
        at(1)
        page.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
        assert keycaps.count() == 0 and page.locator("#app-answer [aria-keyshortcuts]").count() == 0, "askId の無い許可のカードに札が出た"
        for key in ("1", "n", "w"):
            page.keyboard.press(key)
        quiet(sent, "askId の無い許可のカード")
        assert active_of(page) != "app-input", "askId の無い許可のカードで w が入力欄へ移った"

        # 10f) 1 時間より長く出したままのカード: 所要は計器の上限（1 時間）へ丸めて送る＝長く待った分が落ちない（別モデルの見直し low）
        aid = card(A2_REVIEW)
        at(3700)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "1 時間より後の 1", "app-key")
        funnel_has({"ev": "key", "ms": 3600000}, "1 時間を超えた所要が上限へ丸められて計器に載らない")
        st["t"] += 4000

        # 11) ⚙「危ない種類は 2 回」: mac も 1 回目 0 件・5 秒以内の 2 回目で 1 件・押しっぱなしは 0 件・review は 1 回のまま
        set_mode("危ない種類は 2 回", "danger2")
        aid = card(A2_MAC)
        assert risk.is_visible() and line.inner_text() == "1 を 2 回押すと許可します", "危ない種類は 2 回: mac に 2 回押しの札が無い"
        page.keyboard.press("1")
        quiet(sent, "危ない種類は 2 回: mac の 1 回目")
        at(2)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "危ない種類は 2 回: mac の 2 回目", "app-armed")
        aid = card(A2_REVIEW)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "危ない種類は 2 回: review", "app-key")
        card(A2_MAC)
        hold_down("1")
        quiet(sent, "危ない種類は 2 回: mac の押しっぱなし")
        set_mode("全部 1 キー", "all")

        # 12) 「取り違えた」: 21 回目の review では出さない・危ない種類はいつも・押すと ⚙ がオフ・計器に 1 件・オフにしたと知らせる
        page.evaluate("() => localStorage.setItem('aioffice.app.allowKeyCount', '20')")
        shown = len(offers())
        aid = card(A2_REVIEW)
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "21 回目の review", "app-key")
        page.wait_for_function("() => localStorage.getItem('aioffice.app.allowKeyCount') === '21'", timeout=10000)
        assert len(offers()) == shown, "21 回目の review の許可に「取り違えた」を出した"
        aid = card(A2_MAC)
        page.evaluate("() => { window.__a2Click = true; }")
        page.keyboard.press("1")
        sent += 1
        reply_of(aid, sent, "22 回目の mac", "app-key")
        page.wait_for_function("() => localStorage.getItem('aioffice.app.allowKey') === null", timeout=10000)   # オフ＝出荷時の値＝保存を外す
        assert len(offers()) == shown + 1 and "取り違えた" in offers()[-1], offers()
        page.wait_for_function("() => (document.querySelector('#toast')?.innerText || '').includes('数字キーの許可をオフにしました')",
                               timeout=5000)
        deadline = time.monotonic() + 5
        while not any(f.get("ev") == "misallow" for f in funnel) and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert {"ev": "misallow"} in funnel, f"「取り違えた」が計器へ届かない: {funnel}"

        # 13) ⚙「オフ」: 札が出ず、1・n・w は何も起こさない（危ない種類の朱の 1 行は出す）。クリックは今までどおり
        card(A2_REVIEW)
        assert keycaps.count() == 0 and page.locator("#app-answer [aria-keyshortcuts]").count() == 0, "⚙ オフなのに札が出た"
        for key in ("1", "n", "w", "1"):
            page.keyboard.press(key)
        quiet(sent, "⚙ オフ")
        assert active_of(page) != "app-input", "⚙ オフで w が入力欄へ移った"
        card(A2_MAC)
        assert risk.is_visible() and keycaps.count() == 0
        page.keyboard.press("1")
        quiet(sent, "⚙ オフの mac")

        # 計器: 入口の記号の度数（key・click・armed）・許可の POST の所要・「取り違えた」。本文・id は送らない（ev と ms だけ）
        evs = [f.get("ev") for f in funnel]
        for ev in ("key", "click", "armed", "delay_reply", "misallow"):
            assert ev in evs, f"計器に {ev} が無い: {evs}"
        assert all(set(f) <= {"ev", "ms"} for f in funnel), funnel
        assert {"ev": "armed", "ms": 1000} in funnel, f"2 回押しの 1 回目（カードを見てから 1 秒）が計器に無い: {funnel}"
        lines = [json.loads(x) for x in funnel_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        assert any(x.get("ev") == "misallow" for x in lines) and any(x.get("ev") == "key" for x in lines), \
            f"計器のファイルに届いていない: {lines[-6:]}"
        page.evaluate("() => localStorage.removeItem('aioffice.app.allowKey')")
        print(f"  ✓ R142-S1-A2 許可の数字キー: 出荷時はオフ（札なし・1 は効かない）・「全部 1 キー」を選ぶと review・mac とも 1 で通る（mac は朱の 1 行と理由の札）・段不明は 5 秒以内の 2 回目・"
              f"6 秒後は 0 件・⚙「危ない種類は 2 回」と「オフ」・2／3 は何もしない・n で拒否・w で入力欄・押しっぱなし・0.4 秒・"
              f"掲示の入れ替え・表示と違う askId・効かない所・計画の承認・「取り違えた」（21 回目は出さない）・隠しトレイへ届かない・"
              f"via と計器（手数 許可 {hands_permission}／段不明 {hands_twice}）")
    finally:
        context.close()


# ── R144-M3-S2a: 新しく始める（選び口・アプリの端末版）────────────────────────────────────────────────────────
# 選び口を開く→既定は「指定しない」→開始で /api/term/open へ行く本文に旗が無い（偽の CLI が受けた引数にも無い）／道具とモデルと effort を
# 選ぶと表に在る組だけが送られる（effort の候補は選んだモデルの列だけ）／開いている間は J／K・数字が後ろへ届かない・閉じると元どおり／
# 「スマホから触る」と名前／配備で閉じる旨の 1 行／Codex だけのプロジェクト（自動の実行だけのフォルダは出ない）／同じ名前の候補は親フォルダの
# 名前 1 語で見分ける（応答にパスは無い）／紐付く前の端末の一覧・選択・終了／置き場の項（偽の答えで 2 つ＝使える物だけ並び、既定でない値だけ
# place で送る・使えない置き場は断って別の置き場へ替えない）／注意書きは言い切らない／一覧が届いて中央に出すまで選び口は「起動中…」のまま・
# 送った後は Esc で閉じられる（手で focus() を足さない）・始めている途中で閉じて別の会話（または元の会話の入力欄）へ移ったら、届いた端末は一覧に
# 足すだけ（選択とフォーカスを奪わない・知らせ 1 行）・起こせた後の一覧の失敗は「開きました・一覧を読み直せませんでした」・閉じた後に断られたら知らせる。
# 自分の daemon（一時 HOME・偽の claude／codex＝受けた引数を書いて待つだけ＝実物の CLI を起こさない・モデルを呼ばない）。掲示は心拍つき。
# daemon の「一時の置き場」は OFFICE_SCRATCH_ROOTS で一時フォルダの中の scratch だけ＝チェックアウトが /tmp の下でも候補が消えない。
# APP_SMOKE_SHOTS にフォルダを渡すと、選び口と端末の絵を置く（検収の目視用・既定は撮らない）。
FAKE_TERM_CLI = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "9.9.9 (smoke)"; exit 0; fi
n=0
while [ -e "{out}/{name}.$n" ]; do n=$((n+1)); done
for a in "$@"; do printf '%s\\n' "$a"; done > "{out}/{name}.$n"
echo "SMOKE {name} READY"
exec sleep 600
"""
TOOLS_TABLE = {t["id"]: t for t in json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))}
S2A_OPEN_KEYS = {"kind", "projectId", "cols", "rows"}
# 選び口の注意書き（言い切らない・差し戻し 2 回目の 9）
S2A_PICK_NOTE = "この起動にだけ指定します。CLI が既定の設定を書き換えたときは、気づいた時点で知らせて、その版では指定を止めます"
# 画面の fetch を包む（本物の応答でない答えはブラウザの「Failed to load resource」を出さない）:
#   __s2aOpenMode: "pass"／"hold"（/api/term/open を __s2aReleaseOpen() まで送らない）／"fail"（合図で 429 too_many）
#   __s2aListMode: "pass"／"hold"（/api/term/list を __s2aReleaseList() まで止める＝止めた分は合図の時に本物を取る）／"fail"（すぐ 500）
#   数: __s2aOpens（送ろうとした open）・__s2aOpenHeld・__s2aOpenDone（画面へ答えが届いた open）・__s2aListHeld・__s2aListFailed。
# 知らせ（#toast の .tmsg）の文は __s2aToasts に控える
S2A_HOLD = """() => {
  if (window.__s2aHooked) return;
  Object.assign(window, { __s2aHooked: true, __s2aOpenMode: "pass", __s2aListMode: "pass", __s2aOpens: 0, __s2aOpenHeld: 0,
    __s2aOpenDone: 0, __s2aListHeld: 0, __s2aListFailed: 0, __s2aToasts: [] });
  const real = window.fetch.bind(window);
  let openRelease = () => {}, listWaiters = [];
  window.__s2aReleaseOpen = () => { const run = openRelease; openRelease = () => {}; run(); };
  window.__s2aReleaseList = () => { const all = listWaiters; listWaiters = []; for (const run of all) run(); };
  const fake = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const done = (p) => p.then((r) => { window.__s2aOpenDone += 1; return r; });
  window.fetch = (input, init) => {
    const url = typeof input === "string" ? input : (input && input.url) || "";
    if (url.includes("/api/term/open")) {
      window.__s2aOpens += 1;
      const mode = window.__s2aOpenMode;
      if (mode === "pass") return done(real(input, init));
      window.__s2aOpenHeld += 1;
      return new Promise((resolve, reject) => {
        openRelease = () => done(mode === "fail" ? Promise.resolve(fake(429, { ok: false, error: "too_many", message: "smoke" }))
          : real(input, init)).then(resolve, reject);
      });
    }
    if (url.includes("/api/term/list")) {
      const mode = window.__s2aListMode;
      if (mode === "fail") { window.__s2aListFailed += 1; return Promise.resolve(fake(500, { ok: false, error: "smoke" })); }
      if (mode === "hold") {
        window.__s2aListHeld += 1;
        return new Promise((resolve, reject) => { listWaiters.push(() => real(input, init).then(resolve, reject)); });
      }
    }
    return real(input, init);
  };
  const box = document.querySelector("#toast");
  new MutationObserver(() => {
    for (const t of box.querySelectorAll(".tmsg")) {
      if (!t.dataset.s2aSeen) { t.dataset.s2aSeen = "1"; window.__s2aToasts.push(t.textContent); }
    }
  }).observe(box, { childList: true, subtree: true });
}"""


def s2a_home(root):
    """一時 HOME: Claude の記録 1 つ（smoke-claude）・人が使った Codex の会話（smoke-codex と、別の場所の同じ名前 2 つ＝smoke-twin）・
    自動の実行だけ（smoke-exec）・偽の CLI。"""
    home, work, argv, bin_dir = root / "home", root / "work", root / "argv", root / "bin"
    for d in (argv, bin_dir, home / ".claude" / "projects" / "smoke-claude", home / ".codex", root / "scratch"):
        d.mkdir(parents=True)
    folders = {name: work / name for name in ("smoke-claude", "smoke-codex", "smoke-exec")}
    folders.update({"twin-alpha": work / "alpha" / "smoke-twin", "twin-beta": work / "beta" / "smoke-twin"})
    for path in folders.values():
        path.mkdir(parents=True)
    (home / ".claude" / "projects" / "smoke-claude" / "s2a-claude.jsonl").write_text(
        json.dumps({"type": "user", "cwd": str(folders["smoke-claude"]), "timestamp": "2026-11-21T00:00:00Z"}) + "\n",
        encoding="utf-8")
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(home / ".codex" / "state_5.sqlite")) as db:
        db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, updated_at INTEGER, cwd TEXT, thread_source TEXT, "
                   "originator TEXT, source TEXT, archived INTEGER DEFAULT 0, rollout_path TEXT DEFAULT '')")
        db.executemany("INSERT INTO threads (id, updated_at, cwd, thread_source, originator, source) VALUES (?,?,?,?,?,?)", [
            ("s2a-codex", int(time.time()) - 600, str(folders["smoke-codex"]), "user", "codex-tui", "vscode"),
            ("s2a-exec", int(time.time()), str(folders["smoke-exec"]), "user", "codex_exec", "exec"),
            # 同じ名前の 2 つは古い時刻（候補の末尾＝上の 2 つの順を変えない）
            ("s2a-twin-a", 1_700_000_200, str(folders["twin-alpha"]), "user", "codex-tui", "vscode"),
            ("s2a-twin-b", 1_700_000_100, str(folders["twin-beta"]), "user", "Codex Desktop", "vscode")])
        db.commit()
    bins = {}
    for name in ("claude", "codex"):
        exe = bin_dir / name
        exe.write_text(FAKE_TERM_CLI.format(out=argv, name=name), encoding="utf-8")
        exe.chmod(0o755)
        bins[name] = str(exe)
    import hashlib
    pid = {name: hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12] for name, path in folders.items()}
    return home, argv, bins, pid


def s2a_argv(argv_dir, name, index, timeout=15):
    """偽の CLI が受けた引数（1 行 1 つ）。"""
    path = argv_dir / f"{name}.{index}"
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file() and path.read_text(encoding="utf-8").endswith("\n"):
            return path.read_text(encoding="utf-8").splitlines()
        time.sleep(0.1)
    raise AssertionError(f"偽の CLI が起きない（{path.name}）")


def s2a_api(port, method, path, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"X-Office-Local": "1", "Content-Type": "application/json",
                                          "Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read().decode("utf-8") or "null")


def check_new_session(browser, world, errors):
    """R144-M3-S2a の節（上の見出しの全部）。自分の daemon と一時 HOME で回し、起こした端末は全部閉じてから終える。"""
    shots = os.environ.get("APP_SMOKE_SHOTS")
    TMP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="app-smoke-s2a-", dir=TMP) as temp:
        root = pathlib.Path(temp)
        home, argv_dir, bins, pid = s2a_home(root)
        port = free_port()
        proc = start_server(port, home, {
            "HOME": str(home), "OFFICE_DATA": str(home / "data"), "OFFICE_CONFIG": str(home / "data" / "office_config.json"),
            "OFFICE_CLAUDE_BIN": bins["claude"], "OFFICE_CODEX_BIN": bins["codex"], "OFFICE_AGENTS_CLI": "0",
            "OFFICE_IDENTITY": "0", "OFFICE_SCRATCH_ROOTS": str(root / "scratch")})
        (home / "data").mkdir(exist_ok=True)
        approvals = home / ".claude" / "office_approvals"
        approvals.mkdir(parents=True, exist_ok=True)
        stop_heartbeat = start_heartbeat(approvals)
        context = browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
        page = context.new_page()
        labels = ["案A", "案B", "案C", "案D"]
        question = {"tool": "AskUserQuestion", "kind": "question", "title": "どれで進めますか？", "options": labels,
                    "qn": 1, "multi": 0, "questions": [{"q": "どれで進めますか？", "options": labels, "multi": 0}]}
        aid = "5a" * 16
        current = {"w": turn_world(world, approvals, [(TURN_A, aid, 3), (TURN_B, "5b" * 16, 2)], {TURN_A: question})}
        opens, replies, page_errors = [], [], []
        try:
            configure(page, current["w"], page_errors, [])
            page.route("**/api/office*", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(current["w"], ensure_ascii=False)))
            page.on("request", lambda r: opens.append(r.post_data_json) if r.method == "POST"
                    and urlparse(r.url).path == "/api/term/open" else None)
            page.on("request", lambda r: replies.append(r.url) if r.method == "POST"
                    and urlparse(r.url).path.startswith(("/api/approval/", "/api/instruct")) else None)
            page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); "
                                 "localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
            page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
            page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
            step = lambda t: page.evaluate("(t) => __office.debug.step(t)", t)  # noqa: E731
            blur = lambda: page.evaluate("() => document.activeElement?.blur()")  # noqa: E731
            answered = lambda: sorted(p.name for p in approvals.glob("*.reply.json"))  # noqa: E731

            def open_picker():
                page.locator("#app-new").click()
                page.locator("#app-new-start").click()
                page.wait_for_selector("#app-pick", timeout=10000)
                page.wait_for_function("() => !document.querySelector('#app-pick-start').disabled", timeout=15000)

            def options(selector):
                return page.locator(f"{selector} option").evaluate_all("os => os.map(o => o.value)")

            # 1) 開いている間は J／K・数字が後ろへ届かない・閉じると元どおり（数字は単一選択の質問のカードで確かめる）
            page.evaluate("([w, s]) => { __office.inject(w); __office.debug.select(s); }", [current["w"], TURN_A])
            step(10)
            blur()
            assert selected(page) == TURN_A and turn_rows(page) == [[TURN_A, "1"], [TURN_B, "2"]], turn_rows(page)
            page.wait_for_selector("#app-answer button[data-answer]", timeout=10000)
            assert page.locator("#app-new-start").is_hidden(), "選び口の入口がメニューの外に出ている"
            open_picker()
            step(12)
            assert page.locator("#app-pick-tool").input_value() == "claude"
            for sel in ("#app-pick-model", "#app-pick-effort"):
                assert page.locator(sel).input_value() == "", f"{sel} の既定が「指定しない」でない"
                assert page.locator(f"{sel} option:checked").inner_text() == "指定しない（既定のまま）"
            assert page.locator("#app-pick-place").is_hidden(), "使える置き場が 1 つだけなのに「置き場」の項が出た"
            assert page.locator("#app-pick-deploy").inner_text() == "アプリの更新（配備）で閉じます"
            picker_text = page.locator("#app-pick").inner_text()
            assert "既定は変えません" not in picker_text and S2A_PICK_NOTE in picker_text, \
                f"選び口の注意書きが言い切っている／新しい文でない: {picker_text!r}"
            assert page.locator("#app-pick-phone-box").is_visible() and page.locator("#app-pick-name").is_visible()
            projects = options("#app-pick-project")
            assert projects == [pid["smoke-claude"], pid["smoke-codex"], pid["twin-alpha"], pid["twin-beta"]], \
                f"候補（Codex だけ・exec だけの絞り）が違う: {projects}"
            labels_shown = page.locator("#app-pick-project option").all_inner_texts()
            assert labels_shown == ["smoke-claude", "smoke-codex", "smoke-twin（alpha）", "smoke-twin（beta）"], \
                f"同じ名前の候補を見分けられない（ぶつかった候補だけに親フォルダの名前 1 語）: {labels_shown}"
            raw_targets = json.dumps(s2a_api(port, "GET", "/api/term/targets"), ensure_ascii=False)
            assert str(root) not in raw_targets and str(home) not in raw_targets and '"/' not in raw_targets, \
                "候補の応答にパスが出た"
            computed_design(page)                              # 選び口も禁止の見た目（左の帯・影・グラデーション）を持たない
            if shots:
                page.screenshot(path=str(pathlib.Path(shots) / "s2a_picker.png"))
            # 1 つ押すたびに見る（J と K を続けて押すと行って戻って見分けられない）。フォーカスは選び口の中のボタンと、
            # 外へ外れた形（body）の両方＝門（coveredBy）が選び口を覆う面として数えているかを、フォーカスの決まりと分けて見る
            for where in ("#app-pick-start", "body"):
                if where == "body":
                    blur()
                else:
                    page.locator(where).focus()
                for key in ("j", "k", "2", "1"):
                    page.keyboard.press(key)
                    time.sleep(0.25)
                    assert selected(page) == TURN_A and not replies and answered() == [], \
                        f"選び口が開いている間に {key}（フォーカス {where}）が後ろへ届いた: {selected(page)} {replies} {answered()}"
            assert page.locator("#app-pick").is_visible(), "キーで選び口が閉じた"
            page.locator("#app-pick-tool").focus()                # Esc はモーダルの中で受ける
            page.keyboard.press("Escape")
            page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=5000)
            blur()
            page.keyboard.press("j")
            assert selected(page) == TURN_B, "選び口を閉じても J が効かない"
            page.keyboard.press("k")
            assert selected(page) == TURN_A, "選び口を閉じても K が効かない"
            step(20)
            blur()
            page.keyboard.press("2")
            reply = wait_file(approvals / f"{TURN_A}.{aid}.reply.json")
            assert reply["message"] == "選択肢「案B」でお願いします。", reply
            assert opens == [], "キーで端末を起こした"
            print("  ✓ R144-M3-S2a 選び口: 既定は「指定しない」・置き場の項は使える物が 1 つなら出ない・配備で閉じる旨の 1 行・"
                  "同じ名前の候補だけ親フォルダの名前 1 語で見分ける（応答にパス無し）・"
                  "開いている間は J／K・数字が後ろへ届かない（選択そのまま・答え 0）・閉じると J／K と数字が元どおり")

            # 2) 既定のまま始める＝本文にも引数にも旗が無い・中央に端末・開いた端末の一覧
            open_picker()
            page.locator("#app-pick-project").select_option(pid["smoke-claude"])
            page.locator("#app-pick-start").click()
            page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=15000)
            assert opens[-1] == {"kind": "claude", "projectId": pid["smoke-claude"], "cols": 100, "rows": 30}, opens[-1]
            got = s2a_argv(argv_dir, "claude", 0)
            assert len(got) == 2 and got[0] == "--session-id" and re.fullmatch(r"[0-9a-f-]{36}", got[1]), f"指定なしで旗を付けた: {got}"
            page.wait_for_function("() => (document.querySelector('#app-terminal')?.innerText || '').includes('SMOKE claude READY')",
                                   timeout=20000)
            assert page.locator("#app-title").inner_text() == "Claude の端末"
            assert page.locator("#app-term-end").is_visible() and page.locator("#app-compose").is_hidden()
            assert page.locator("#app-terminal-toggle").is_hidden(), "会話の無い端末に「会話に戻る」を出した"
            page.wait_for_function("() => document.querySelectorAll('#app-open-term-list .app-open-term').length === 1", timeout=10000)
            assert page.locator("#app-open-terms").is_visible()
            print("  ✓ R144-M3-S2a 既定のまま始める: /api/term/open の本文は kind・projectId・cols・rows だけ・偽の CLI の引数は "
                  "--session-id だけ・中央に端末（題「Claude の端末」・［端末を終える］・指示欄なし）・左に「アプリの端末」1 行")

            # 3) 道具・モデル・effort を選ぶ＝表に在る組だけ（effort の候補は選んだモデルの列）・Codex だけのプロジェクト
            open_picker()
            page.locator("#app-pick-tool").select_option("codex")
            assert page.locator("#app-pick-phone-box").is_hidden(), "Codex に「スマホから触る」を出した"
            codex = TOOLS_TABLE["codex"]
            assert options("#app-pick-model") == [""] + [m["id"] for m in codex["models"]]
            assert options("#app-pick-effort") == [""] + codex["efforts"]
            for m in codex["models"]:
                page.locator("#app-pick-model").select_option(m["id"])
                assert options("#app-pick-effort") == [""] + m["efforts"], f"{m['short']} の effort の候補が表と違う"
            lightest = codex["models"][-1]
            page.locator("#app-pick-model").select_option(lightest["id"])
            assert "ultra" not in options("#app-pick-effort"), "最軽量の行に ultra を出した"
            page.locator("#app-pick-effort").select_option("max")
            page.locator("#app-pick-project").select_option(pid["smoke-codex"])
            page.locator("#app-pick-start").click()
            page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=15000)
            assert opens[-1] == {"kind": "codex", "projectId": pid["smoke-codex"], "cols": 100, "rows": 30,
                                 "model": lightest["id"], "effort": "max"}, opens[-1]
            assert s2a_argv(argv_dir, "codex", 0) == ["-m", lightest["id"], "-c", "model_reasoning_effort=max"]
            page.wait_for_function("() => (document.querySelector('#app-terminal')?.innerText || '').includes('SMOKE codex READY')",
                                   timeout=20000)
            assert page.locator("#app-title").inner_text() == "Codex の端末"

            # 4) 「スマホから触る」と名前（Claude）＝サーバーが --remote-control・-n に組む
            open_picker()
            claude = TOOLS_TABLE["claude"]
            page.locator("#app-pick-model").select_option(claude["models"][0]["id"])
            page.locator("#app-pick-effort").select_option("low")
            page.locator("#app-pick-remote").check()
            page.locator("#app-pick-name").fill("スモーク 1")
            if shots:
                page.screenshot(path=str(pathlib.Path(shots) / "s2a_picker_chosen.png"))
            page.locator("#app-pick-start").click()
            page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=15000)
            assert opens[-1] == {"kind": "claude", "projectId": pid["smoke-claude"], "cols": 100, "rows": 30,
                                 "model": claude["models"][0]["id"], "effort": "low", "remoteControl": True,
                                 "name": "スモーク 1"}, opens[-1]
            got = s2a_argv(argv_dir, "claude", 1)
            assert got[0] == "--session-id" and got[2:] == ["--model", claude["models"][0]["id"], "--effort", "low",
                                                           "--remote-control", "-n", "スモーク 1"], got
            for body in opens:
                assert set(body) <= S2A_OPEN_KEYS | {"model", "effort", "remoteControl", "name", "place"}, body
            print("  ✓ R144-M3-S2a 道具とモデルと effort: 候補は表の組だけ（モデルごとの effort・最軽量の行に ultra 無し）・"
                  "送る本文と偽の CLI の引数は選んだ表の値だけ・Codex だけのプロジェクトで Codex・「スマホから触る」と名前は "
                  "--remote-control と -n に")

            # 5) 開いた端末の一覧から選ぶ・終える
            page.wait_for_function("() => document.querySelectorAll('#app-open-term-list .app-open-term').length === 3", timeout=10000)
            rows = page.locator("#app-open-term-list .app-open-term")
            texts = rows.all_inner_texts()
            assert any(t.startswith("Codex") and "smoke-codex" in t for t in texts), texts
            rows.filter(has_text="Codex").click()
            page.wait_for_function("() => document.querySelector('#app-title').textContent === 'Codex の端末'", timeout=10000)
            assert rows.filter(has_text="Codex").get_attribute("aria-current") == "true"
            if shots:
                page.screenshot(path=str(pathlib.Path(shots) / "s2a_open_terms.png"))
            page.locator("#app-term-end").click()
            page.wait_for_selector("#app-term-end-ok", timeout=5000)
            page.locator("#app-term-end-ok").click()
            page.wait_for_function("() => document.querySelectorAll('#app-open-term-list .app-open-term').length === 2", timeout=15000)
            assert not any(t["kind"] == "codex" and t["alive"] for t in s2a_api(port, "GET", "/api/term/list")["terms"]), \
                "終えた端末がサーバーに残っている"
            page.wait_for_function("() => document.querySelector('#app-term-end').hidden", timeout=10000)
            sessions = {r.get("session") for r in [*world["roster"], *world.get("employees", [])]}
            assert selected(page) in sessions, f"終えた端末を見ていた後、会話の相手へ戻らない: {selected(page)}"
            print("  ✓ R144-M3-S2a 開いた端末の一覧: 紐付く前の端末 3 本が並び、押すと中央に出る（aria-current）・"
                  "［端末を終える］→確認でサーバーの端末も閉じ、一覧から消えて別の相手へ戻る")

            # 6) 置き場の項（偽の答えで 2 つ）: 使える物だけ並び、既定でない値だけ place で送る・使えない置き場は断る（別へ替えない）
            real = s2a_api(port, "GET", "/api/term/targets")
            fake = {**real, "places": {"usable": ["app", "pty"], "default": "app"}}
            page.route("**/api/term/targets", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                        body=json.dumps(fake)))
            try:
                alive = lambda: sum(1 for t in s2a_api(port, "GET", "/api/term/list")["terms"] if t["alive"])  # noqa: E731
                # a) 項は使える 2 つだけ・既定（型 A）のまま始めると place は送らない（この daemon では型 A が使えない＝既定のアプリの端末）
                open_picker()
                assert page.locator("#app-pick-place").is_visible(), "使える置き場が 2 つなのに項が出ない"
                assert options("#app-pick-place") == ["app", "pty"]
                assert page.locator("#app-pick-place option").all_inner_texts() == ["アプリ専用の置き場", "アプリの端末"]
                assert page.locator("#app-pick-place").input_value() == "app" and page.locator("#app-pick-deploy").is_hidden()
                page.locator("#app-pick-place").select_option("pty")
                assert page.locator("#app-pick-deploy").is_visible(), "アプリの端末を選んでも配備で閉じる旨が出ない"
                page.locator("#app-pick-place").select_option("app")
                assert page.locator("#app-pick-deploy").is_hidden()
                page.locator("#app-pick-start").click()
                page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=15000)
                assert "place" not in opens[-1], f"既定のままなのに place を送った: {opens[-1]}"
                # b) 使えない置き場（画面に足した値）を送っても、サーバーは断り、黙って別の置き場で起こさない
                before = alive()
                open_picker()
                page.evaluate("() => { document.querySelector('#app-pick-place').add(new Option('borrow', 'borrow')); }")
                page.locator("#app-pick-place").select_option("borrow")
                page.locator("#app-pick-start").click()
                page.wait_for_function("() => document.querySelector('#app-pick-status').textContent.includes('使えません')",
                                       timeout=15000)
                assert opens[-1].get("place") == "borrow", opens[-1]
                assert page.locator("#app-pick").is_visible(), "断られたのに選び口を閉じた"
                assert alive() == before, "使えない置き場を別の置き場で起こした"
                page.keyboard.press("Escape")
                page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=5000)
                # c) 既定でない値（アプリの端末）を選ぶと place で送る
                open_picker()
                page.locator("#app-pick-place").select_option("pty")
                page.locator("#app-pick-start").click()
                page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=15000)
                assert opens[-1].get("place") == "pty", opens[-1]
                assert alive() == before + 1
            finally:
                page.unroute("**/api/term/targets")
            print("  ✓ R144-M3-S2a 置き場の項（偽の答え）: 使える物だけ並ぶ・既定でない値だけ place で送る・アプリの端末のときだけ"
                  "配備で閉じる旨・使えない置き場は断って選び口に理由（別の置き場で起こさない）")

            # 7) 新しく始めた会話が一覧に現れたら、その会話へ選び直す（端末は前に出したまま・左の「アプリの端末」からは外れる）
            sid = s2a_argv(argv_dir, "claude", 3)[1]
            assert selected(page) == "pty:" + next(t["id"] for t in s2a_api(port, "GET", "/api/term/list")["terms"]
                                                   if t["session"] == sid), selected(page)
            linked = deepcopy(current["w"])
            src = next(p for p in linked["roster"] if p["session"] == "sess-fixture-0005")
            brief = deepcopy(src["sessions"][0])
            brief.update(session=sid, name="新しく始めた会話", attention=False, approvalMin=0)
            linked["roster"].append({**deepcopy(src), "session": sid, "name": "新しく始めた会話", "projectId": "s2a0000link1",
                                     "attention": False, "approvalMin": 0, "sessions": [brief]})
            employee = next((e for e in linked.get("employees", []) if e.get("session") == "sess-fixture-0005"), None)
            if employee:
                linked["employees"].append({**deepcopy(employee), "session": sid, "name": "新しく始めた会話",
                                            "attention": False, "approvalMin": 0})
            current["w"] = linked
            page.evaluate("w => window.__office.inject(w)", linked)
            page.wait_for_function("(s) => window.__office.debug.selected() === s", arg=sid, timeout=10000)
            assert page.locator("#app-title").inner_text() == "新しく始めた会話"
            assert page.locator("#app-terminal").is_visible() and page.locator("#app-compose").is_visible(), \
                "会話へ選び直したのに端末が引っ込んだ／指示欄が出ない"
            assert page.locator("#app-term-end").is_hidden()
            page.wait_for_function("() => document.querySelectorAll('#app-open-term-list .app-open-term').length === 3", timeout=10000)
            print("  ✓ R144-M3-S2a 新しく始めた会話が一覧に現れると、その会話へ選び直す（端末は前のまま・指示欄が戻る・"
                  "「アプリの端末」の一覧から外れる）")

            # 8) 始め方（差し戻し 1・2 回目）: 画面の fetch で /api/term/open と /api/term/list を合図まで止める・断る（S2A_HOLD）
            page.evaluate(S2A_HOLD)
            rows_now = lambda: page.evaluate("() => document.querySelectorAll('#app-open-term-list .app-open-term').length")  # noqa: E731
            toasts = lambda: page.evaluate("() => window.__s2aToasts")  # noqa: E731
            counts = lambda: page.evaluate("() => ({ opens: window.__s2aOpens, held: window.__s2aOpenHeld, "  # noqa: E731
                                           "done: window.__s2aOpenDone, toasts: window.__s2aToasts.length })")
            on_term = "() => { const v = window.__office.debug.selected; return String((typeof v === 'function' ? v() : v) || '').startsWith('pty:'); }"

            def make_room():
                """紐付いた会話（sid）の端末のほかを閉じ、同時 4 本の枠を空ける（左の一覧の行が 0 になるまで待つ）。"""
                for t in s2a_api(port, "GET", "/api/term/list")["terms"]:
                    if t["alive"] and t["session"] != sid:
                        s2a_api(port, "POST", "/api/term/close", {"id": t["id"]})
                page.wait_for_function("() => document.querySelectorAll('#app-open-term-list .app-open-term').length === 0",
                                       timeout=15000)

            def start(open_mode="pass", list_mode="pass"):
                page.evaluate("([o, l]) => { window.__s2aOpenMode = o; window.__s2aListMode = l; }", [open_mode, list_mode])
                open_picker()
                page.locator("#app-pick-project").select_option(pid["smoke-claude"])
                before = counts()
                page.locator("#app-pick-start").click()
                return before

            def close_with_escape():
                """手で focus() を足さずに Esc で閉じる（送ったときにフォーカスがダイアログの枠へ移っていること）。"""
                assert page.evaluate("() => document.querySelector('#modalwrap').contains(document.activeElement)"), \
                    f"送った後のフォーカスがダイアログの外: {page.evaluate('() => document.activeElement?.tagName')}"
                page.keyboard.press("Escape")
                page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=5000)

            def settled(label, since):
                """届いた後の行き先が決まるまで待つ（この回の知らせ＝since 件目より後が出た＝一覧に足しただけ／選択が端末の鍵へ
                移った＝奪った）。"""
                page.wait_for_function("""([t, n]) => {
                  const v = window.__office.debug.selected, s = String((typeof v === 'function' ? v() : v) || '');
                  return s.startsWith('pty:') || window.__s2aToasts.slice(n).some((x) => x.includes(t));
                }""", arg=[label, since], timeout=15000)
                time.sleep(1.0)                                   # 一覧の取り直し（最大 4 回）が済んだ後も奪わないこと

            def toasted(label, since):
                page.wait_for_function("([t, n]) => window.__s2aToasts.slice(n).some((x) => x.includes(t))", arg=[label, since],
                                       timeout=15000)

            def kept_input(why):
                assert selected(page) == TURN_A, f"{why}が選択を奪った: {selected(page)}"
                assert page.evaluate("() => document.activeElement?.id") == "app-input", \
                    f"{why}がフォーカスを奪った: {page.evaluate('() => document.activeElement?.className')}"
                page.keyboard.type("xyz")
                assert page.locator("#app-input").input_value().endswith("xyz"), f"{why}: 打鍵が入力欄へ行かない（新しい端末へ行った）"
                page.locator("#app-input").fill("")

            # a) 一覧が届いて中央に出すまで選び口を閉じない（「起動中…」のまま待つ＝待つ間に別の会話へ打てない）・届けば中央に出す
            make_room()
            c = start(list_mode="hold")
            page.wait_for_function("(n) => window.__s2aOpenDone > n", arg=c["done"], timeout=10000)
            time.sleep(0.8)
            assert page.locator("#app-pick").is_visible(), "一覧が届く前に選び口を閉じた（待つ間の打鍵が新しい端末へ行きうる）"
            assert page.locator("#app-pick-start").inner_text() == "起動中…" and page.evaluate("() => window.__s2aListHeld") > 0
            page.evaluate("() => { window.__s2aListMode = 'pass'; window.__s2aReleaseList(); }")
            page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=10000)
            page.wait_for_function(on_term, timeout=10000)
            page.wait_for_function("() => document.querySelector('#app-terminal').contains(document.activeElement)", timeout=10000)

            # b) 送ってから閉じて（Esc・手でフォーカスを足さない）別の会話の入力欄へ移った: 届いた端末は一覧に足すだけ・知らせ 1 行
            make_room()
            c = start(open_mode="hold")
            page.wait_for_function("(n) => window.__s2aOpenHeld > n", arg=c["held"], timeout=10000)
            close_with_escape()
            page.evaluate("(s) => __office.debug.select(s)", TURN_A)
            page.locator("#app-input").focus()
            index = len(list(argv_dir.glob("claude.*")))
            page.evaluate("() => window.__s2aReleaseOpen()")
            settled("端末を開きました", c["toasts"])
            kept_input("閉じた後に届いた端末")
            assert any("端末を開きました" in x for x in toasts()[c["toasts"]:]), "一覧に足した旨の知らせが無い"
            assert rows_now() == 1 and s2a_argv(argv_dir, "claude", index)[2:] == [], "閉じた後に届いた端末に旗が付いた／一覧に無い"

            # c) 起動の答えの後・一覧を待つ間に閉じて、元の会話（選び直さない）の入力欄で書き始めた: 一覧に足すだけ
            make_room()
            c = start(list_mode="hold")
            page.wait_for_function("(n) => window.__s2aOpenDone > n", arg=c["done"], timeout=10000)
            time.sleep(0.5)
            close_with_escape()
            page.locator("#app-input").focus()
            page.keyboard.type("abc")
            page.evaluate("() => { window.__s2aListMode = 'pass'; window.__s2aReleaseList(); }")
            settled("端末を開きました", c["toasts"])
            assert page.locator("#app-input").input_value() == "abc", "一覧を待つ間に書き始めた文の続きが新しい端末へ行った"
            page.locator("#app-input").fill("")
            kept_input("一覧を待つ間に閉じた後に届いた端末")

            # d) 起こせた後に一覧の取り直しだけが失敗: 「開きました・一覧を読み直せませんでした」（起動できなかったとは言わない）・
            #    選び口は閉じる（もう 1 台起こさない）・一覧が戻れば左に出る
            make_room()
            c = start(list_mode="fail")
            page.wait_for_function("(n) => window.__s2aToasts.length > n", arg=c["toasts"], timeout=15000)
            fresh = toasts()[c["toasts"]:]
            assert not any("起動できませんでした" in x for x in fresh), f"起こせた端末を「起動できませんでした」と言った: {fresh}"
            assert any("一覧を読み直せませんでした" in x for x in fresh), f"「開きました・一覧を読み直せませんでした」が無い: {fresh}"
            assert page.evaluate("() => document.querySelector('#modalwrap').hidden"), "起こせた後も選び口を開いたまま（もう 1 台起こせる）"
            assert counts()["opens"] == c["opens"] + 1, "一覧の取り直しの失敗で、起動をやり直した"
            page.evaluate("() => { window.__s2aListMode = 'pass'; }")
            page.wait_for_function("() => document.querySelectorAll('#app-open-term-list .app-open-term').length === 1", timeout=15000)

            # e) 送ってから閉じた後に断られた: 知らせで伝える（選び口はもう無い）
            page.evaluate("(s) => __office.debug.select(s)", TURN_A)
            c = start(open_mode="fail")
            page.wait_for_function("(n) => window.__s2aOpenHeld > n", arg=c["held"], timeout=10000)
            close_with_escape()
            page.locator("#app-input").focus()
            page.evaluate("() => window.__s2aReleaseOpen()")
            toasted("端末は同時に 4 本までです", c["toasts"])
            assert selected(page) == TURN_A and page.evaluate("() => document.activeElement?.id") == "app-input"
            page.evaluate("() => { window.__s2aOpenMode = 'pass'; window.__s2aListMode = 'pass'; }")
            print("  ✓ R144-M3-S2a 始め方: 一覧が届いて中央に出すまで選び口は「起動中…」のまま・送った後は Esc で閉じられる（フォーカスは枠）・"
                  "閉じた後に届いた端末は一覧に足すだけ（選択・フォーカス・打鍵はそのまま）と知らせ・起こせた後の一覧の失敗は"
                  "「開きました・一覧を読み直せませんでした」で起動をやり直さない・閉じた後に断られたら知らせ")
        finally:
            try:
                for term in s2a_api(port, "GET", "/api/term/list")["terms"]:
                    s2a_api(port, "POST", "/api/term/close", {"id": term["id"]})
            except Exception as exc:                     # noqa: BLE001 - 片づけの失敗は理由を添えて続ける（偽の CLI は 600 秒で終わる）
                errors.append(f"S2a の端末の片づけ: {type(exc).__name__}")
            # 断られるのを確かめた 1 回（使えない置き場＝409）はブラウザが「Failed to load resource」と出す＝それだけは数えない
            errors.extend(e for e in page_errors if "status of 409" not in e)
            context.close()
            stop_heartbeat()
            proc.terminate()
            proc.wait(timeout=5)


# ── R144-M3-S1c: 端末の会話の追従（明るい画面・N7・R2-6・正本= docs/session-identity.md 13 節）────────────────────────
# 本人の裁定（2026-11-27「宛先は本人が替える」）: 端末の会話が替わっても選び・入力欄・下書き・フォーカス・回答キーの宛先は替えない
# ＝作業ビューは同じ端末を出し続け、見出しの下に 1 行「この端末は新しい会話に移りました［切り替える］」。
# 自分の daemon（一時 HOME・偽の claude＝tests/_fake_agents_cli.py の agents --json と /clear・/resume <sid>・本物の claude もモデルも呼ばない）:
#   1) 一覧に居る会話 S0（アプリの端末が持つ）を選んで書きかけ（入力欄にフォーカス）→ 端末で /clear → 選び・入力欄の値・フォーカス・
#      結びは S0 のまま・端末は出たまま・1 行が出る・続けて打った文字は S0 の入力欄へ
#   2) ［切り替える］→ 本人の選び（S1 は一覧に無い＝鍵 pty:<id>・端末を前に）→ S1 が一覧に現れたら S1 へ（入力欄は S1 の下書き）・
#      下書きは sessionId ごと
#   3) ボスの下書きの［入れる］（S1＝端末が持つ会話）→ /clear（S2）→ 選びも入れた文もボスの控えも S1 のまま・1 行 →［切り替える］で S2
#      （一覧に居る）→ S1 を選ぶと入れた文が戻る
#   4) 端末が持たなくなった S1 を選んだまま /clear（S3）→ 選びも入れた文も動かない・1 行も出ない（結びが無い）
#   5) 端末が見せている会話が一覧（/api/office）から先に消えた → 結んだ端末の鍵 pty:<id>（一覧の先頭へ移らない・S1c の前からある
#      自動の選び直しの道）→ /clear の新しい会話が一覧に現れたら選び直す
#   6) 入力欄で打っている途中に端末の会話が一覧の会話へ替わる（/resume）→ 選び・フォーカス・入力欄はそのまま（打った数字も入力欄へ＝
#      回答・許可のキーにならない）→［切り替える］で選ぶとその会話の下書き
#   7) 同じ会話を 2 本の端末が見せる（/resume）→ 結びは見ていた端末のまま → 見ていた端末が離れても（/clear）見ていた端末のまま・1 行 →
#      新しい会話を見せる端末が 2 本でも［切り替える］は見ていた端末に結ぶ
S1C_REPLY = "## 提案\n- 推し: 表の列を 1 つ減らす\n"


def s1c_wait_session(port, tid, old, timeout=20):
    """/api/term/list のその端末の session が old から替わるまで待つ → (新しい行, 秒)。"""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        got = next((t for t in s2a_api(port, "GET", "/api/term/list")["terms"] if t["id"] == tid), None)
        if got and got["session"] != old:
            return got, time.monotonic() - start
        time.sleep(0.25)
    raise AssertionError(f"/clear の後も端末の session が替わらない（{timeout} 秒）")


def s1c_clear(port, tid, line="/clear"):
    """端末の入力の口へ 1 行（既定は「/clear」）と Enter（本人が端末で打つのと同じ打鍵）。"""
    import base64
    s2a_api(port, "POST", "/api/term/input", {"id": tid, "data": base64.b64encode(line.encode("utf-8") + b"\r").decode("ascii")})


def check_term_follow(browser, world, errors):
    """R144-M3-S1c の節（上の見出しの全部）。自分の daemon と一時 HOME で回し、起こした端末は閉じてから終える。"""
    import hashlib
    from ui_shot import boss_fixture
    brief = boss_fixture("boss", json.loads(BOSS_WORLD.read_text(encoding="utf-8")))["brief"]
    with tempfile.TemporaryDirectory(prefix="app-smoke-s1c-") as temp:
        root = pathlib.Path(temp)
        home, work = root / "home", root / "work" / "smoke-s1c"
        (home / ".claude" / "projects" / "smoke-s1c").mkdir(parents=True)
        (home / "data").mkdir()
        work.mkdir(parents=True)
        (home / ".claude" / "projects" / "smoke-s1c" / "s1c.jsonl").write_text(
            json.dumps({"type": "user", "cwd": str(work), "timestamp": "2026-11-26T00:00:00Z"}) + "\n", encoding="utf-8")
        fake = make_fake_claude(root / "fake")
        project = hashlib.sha1(str(work).encode("utf-8")).hexdigest()[:12]
        port = free_port()
        # OFFICE_AGENTS_CLI=1: 親の環境に 0 があっても偽の claude の一覧を読む（見直し 2 回目 low＝読み手が disabled のまま待ちが切れていた）
        proc = start_server(port, home, {"OFFICE_DATA": str(home / "data"), "OFFICE_CONFIG": str(home / "data" / "office_config.json"),
                                         "OFFICE_CLAUDE_BIN": fake, "OFFICE_AGENTS_CLI": "1", "OFFICE_IDENTITY": "0",
                                         "OFFICE_SOURCES_CODEX": "0"})
        context = browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
        page_errors = []
        try:
            term = s2a_api(port, "POST", "/api/term/open", {"kind": "claude", "projectId": project})["term"]
            tid, s0 = term["id"], term["session"]
            key = "pty:" + tid
            current = {"world": roster_with(world, s0), "brief": brief,
                       "drafts": {"v": 1, "ok": True, "at": 1753800000, "drafts": []}}
            page = context.new_page()
            configure(page, current["world"], page_errors, [])
            boss_quiet_events(page)
            page.unroute("**/api/office*")
            page.route("**/api/office*", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                     body=json.dumps(current["world"], ensure_ascii=False)))
            page.route("**/api/boss/*", boss_draft_route(current, set(), set()))
            seen = boss_watch(page)
            page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); "
                                 "localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
            page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
            page.wait_for_function("window.__office && window.__office.ready", timeout=30000)

            def inject(*sids):
                current["world"] = roster_with(world, *sids)
                page.evaluate("w => window.__office.inject(w)", current["world"])

            def pick(sid):
                assert page.evaluate("(s) => window.__office.debug.select(s)", sid), f"選べない: {sid}"

            def wait_selected(sid, why):
                try:
                    page.wait_for_function("(s) => window.__office.debug.selected() === s", arg=sid, timeout=15000)
                except Exception as exc:  # noqa: BLE001 — 待ちの失敗は理由を添えて赤にする
                    raise AssertionError(f"{why}: 選択は {selected(page)}") from exc

            value = lambda: page.locator("#app-input").input_value()  # noqa: E731

            def notice():
                return page.evaluate("() => !document.querySelector('#app-term-moved').hidden")

            def wait_notice(why, timeout=20000):
                try:
                    page.wait_for_function("() => !document.querySelector('#app-term-moved').hidden", timeout=timeout)
                except Exception as exc:  # noqa: BLE001 — 待ちの失敗は理由を添えて赤にする
                    raise AssertionError(f"{why}: 1 行が出ない（選び {selected(page)}）") from exc

            def key_term():
                return (page.evaluate("() => window.__office.debug.keyBound()") or {}).get("term")

            def holds(sid, term_id, why, ms=4500):
                """ms の間ずっと選びと表示の結びが同じか（宛先が勝手に替わらない・端末の一覧の取り直し 3 秒を跨ぐ）"""
                end = time.monotonic() + ms / 1000
                while time.monotonic() < end:
                    got = (selected(page), key_term())
                    assert got == (sid, term_id), f"{why}: 選び・結びが {got}"
                    page.wait_for_timeout(250)

            def focused():
                return page.evaluate("() => document.activeElement === document.querySelector('#app-input')")

            box = page.locator("#app-input")

            # 1) S0（端末が持つ会話）を選んで書きかけ（入力欄にフォーカス）→ /clear → 選び・入力欄・フォーカス・結びは S0 のまま・1 行
            pick(s0)
            page.wait_for_function("() => !document.querySelector('#app-terminal-toggle').hidden", timeout=15000)
            assert key_term() == tid, f"選んだ会話が端末に結ばれない: {key_term()}"
            box.fill("書きかけ S0")
            box.focus()
            s1c_clear(port, tid)
            got, took = s1c_wait_session(port, tid, s0)
            s1 = got["session"]
            assert got["linkState"] == "ok" and isinstance(got["identityAgeSec"], int), got
            wait_notice("端末の会話が替わったのに 1 行が出ない")
            holds(s0, tid, "端末の会話が替わったら選びか結びが替わった")
            assert value() == "書きかけ S0" and focused(), f"端末の会話が替わったら入力欄の値かフォーカスが替わった: {value()!r} {focused()}"
            assert not page.locator("#app-terminal-toggle").is_hidden(), "端末の会話が替わったら端末が引っ込んだ（表示が端末に付いて行かない）"
            line = page.locator("#app-term-moved").inner_text()
            assert line.startswith("この端末は新しい会話に移りました") and line.rstrip().endswith("切り替える"), line
            page.keyboard.type("zz")
            assert value() == "書きかけ S0zz", f"続けて打った文字が S0 の入力欄に入らない: {value()!r}"
            print(f"  ✓ R144-M3-S1c /clear（{took:.1f} 秒で /api/term/list の session が替わる・linkState ok）→ 選び・入力欄の値・フォーカス・"
                  "結びは S0 のまま（端末は出たまま・続けて打った文字も S0 の入力欄）・1 行「この端末は新しい会話に移りました［切り替える］」")

            # 2) ［切り替える］→ 本人の選び（S1 は一覧に無い＝鍵 pty:<id>）→ S1 が一覧に現れたら S1 へ・下書きは sessionId ごと
            page.click("#app-term-moved-go")
            wait_selected(key, "［切り替える］で端末の鍵（pty:<id>）を選ばない")
            page.wait_for_function("() => !document.querySelector('#app-terminal').hidden", timeout=10000)
            assert page.locator("#app-compose").is_hidden() and not notice(), "鍵を選んだのに指示欄か 1 行が出ている"
            inject(s0, s1)
            wait_selected(s1, "新しい会話が一覧に現れても選び直さない")
            assert value() == "" and key_term() == tid, f"新しい会話の入力欄が新しい下書きでない／結びが違う: {value()!r} {key_term()}"
            box.fill("下書き S1")
            pick(s0)
            assert value() == "書きかけ S0zz", f"切り替える前の書きかけが古い会話の下書きとして残っていない: {value()!r}"
            pick(s1)
            assert value() == "下書き S1", f"新しい会話の下書きが戻らない: {value()!r}"
            print("  ✓ R144-M3-S1c ［切り替える］で本人の選び（一覧に無い会話＝鍵 pty:<id>）→ 一覧に現れたらその会話へ・"
                  "下書きは sessionId ごと（切り替える前の書きかけは古い会話の物として残る）")

            # 3) ボスの下書きの［入れる］（端末が持つ S1）→ /clear（S2）→ 選び・入れた文・ボスの控えは S1 のまま →［切り替える］で S2
            current["drafts"] = boss_draft_fixture({s1: ("端末の会話 2", S1C_REPLY, True)}, world=current["world"])
            ident, text = current["drafts"]["drafts"][0]["id"], current["drafts"]["drafts"][0]["text"]
            page.evaluate("() => window.__office.debug.bossDraftsReload()")
            insert = page.locator(f'#app-boss-drafts [data-draft-id="{ident}"] .app-boss-draft-insert')
            insert.wait_for(state="visible", timeout=15000)
            insert.click()
            insert.click()
            page.wait_for_function("(t) => document.querySelector('#app-input').value === t", arg=text, timeout=10000)
            assert selected(page) == s1
            bound = lambda: [b["sid"] for b in page.evaluate("() => window.__office.debug.boss()")["drafts"]["bound"]]  # noqa: E731
            assert bound() == [s1], f"ボスの控えが S1 でない: {bound()}"
            s1c_clear(port, tid)
            got, _took = s1c_wait_session(port, tid, s1)
            s2 = got["session"]
            wait_notice("ボスの下書きを入れた会話の端末で /clear しても 1 行が出ない")
            holds(s1, tid, "ボスの下書きを入れた会話の端末で /clear したら選びか結びが替わった")
            assert value() == text and bound() == [s1], f"/clear で入れた文かボスの控えが動いた: {value()!r} {bound()}"
            inject(s0, s1, s2)
            page.click("#app-term-moved-go")
            wait_selected(s2, "［切り替える］で一覧に居る新しい会話を選ばない")
            assert value() == "" and key_term() == tid, f"新しい会話の入力欄にボスの文が付いて来た／結びが違う: {value()!r} {key_term()}"
            pick(s1)
            assert value() == text and bound() == [s1], f"ボスの下書きを入れた文が古い会話（S1）の下書きとして残っていない: {value()!r} {bound()}"
            print("  ✓ R144-M3-S1c ボスの下書きの［入れる］（端末が持つ会話）→ /clear → 選び・入れた文・ボスの控えは古い会話のまま →"
                  "［切り替える］で新しい会話（入力欄は新しい下書き）・古い会話を選ぶと入れた文が戻る")

            # 4) 端末が持たなくなった S1 を選んだまま /clear（S3）→ 選択も入れた文も動かない・1 行も出ない（結びが無い）
            s1c_clear(port, tid)
            s3 = s1c_wait_session(port, tid, s2)[0]["session"]
            page.wait_for_timeout(4500)                        # 画面の端末の一覧の取り直し（3 秒）を 1 回は跨ぐ
            assert selected(page) == s1 and value() == text and bound() == [s1] and not notice(), \
                f"端末が持たなくなった会話の選択・入れた文が /clear で動いた／1 行が出た: {selected(page)} {value()!r} {bound()} {notice()}"
            assert not boss_posts(seen, "/api/instruct"), f"追従の間に指示を送った: {boss_posts(seen, '/api/instruct')}"
            print("  ✓ R144-M3-S1c 端末が持たなくなった会話を選んでいる間の /clear では、選択も入れた文も動かない（1 行も出ない）・指示は 0 件")

            def shown_term():
                return page.evaluate("() => document.querySelector('#app-terminal').hidden ? null"
                                     " : document.querySelector('#app-terminal .cpxt:not([hidden])')?.dataset.term || null")

            # 5) 端末が見せている会話が一覧から先に消えた（/api/office が端末の一覧より先に届いた形）→ 鍵 pty:<id>（一覧の先頭へ移らない）
            inject(s0, s1, s2, s3)
            pick(s3)
            page.wait_for_function("() => !document.querySelector('#app-terminal-toggle').hidden", timeout=15000)
            inject(s0, s1, s2)                                  # 端末はまだ S3 を見せている（/clear の前）
            wait_selected(key, "端末が見せている会話が一覧から先に消えたとき、結んだ端末の鍵（pty:<id>）を選ばない（一覧の先頭へ移った）")
            page.wait_for_timeout(1500)
            assert selected(page) == key, f"鍵を選んだ後に一覧の先頭へ移った: {selected(page)}"
            s1c_clear(port, tid)
            s4 = s1c_wait_session(port, tid, s3)[0]["session"]
            inject(s0, s1, s2, s4)
            wait_selected(s4, "一覧から先に消えた後の /clear の新しい会話へ選び直さない")
            print("  ✓ R144-M3-S1c 端末が見せている会話が一覧から先に消えても、結んだ端末の鍵 pty:<id> を選ぶ（一覧の先頭へ移らない）"
                  "→ /clear の新しい会話が一覧に現れたら選び直す")

            # 6) 入力欄で打っている途中に端末の会話が一覧の会話（S0）へ替わる（/resume）→ 選び・フォーカス・入力欄はそのまま
            box.fill("打ちかけ S4")
            box.focus()
            s1c_clear(port, tid, f"/resume {s0}")
            s1c_wait_session(port, tid, s4)
            wait_notice("端末の会話が一覧の会話へ替わっても 1 行が出ない")
            holds(s4, tid, "端末の会話が一覧の会話へ替わったら選びか結びが替わった")
            assert focused() and value() == "打ちかけ S4", f"入力欄のフォーカスか値が替わった: {focused()} {value()!r}"
            page.keyboard.type("1")
            assert value() == "打ちかけ S41", f"打った数字が入力欄に入らない（回答・許可のキーになった）: {value()!r}"
            page.click("#app-term-moved-go")
            wait_selected(s0, "［切り替える］で一覧に居る新しい会話を選ばない")
            assert value() == "書きかけ S0zz", f"切り替えた先の入力欄がその会話の下書きでない: {value()!r}"
            pick(s4)
            assert value() == "打ちかけ S41", f"切り替える前に打っていた文が古い会話の下書きとして残っていない: {value()!r}"
            print("  ✓ R144-M3-S1c 入力欄で打っている途中に端末の会話が替わっても、選び・フォーカス・入力欄はそのまま（打った数字も入力欄へ）"
                  "→［切り替える］で選ぶとその会話の下書き・打っていた文は古い会話の下書き")

            # 7) 同じ会話を 2 本の端末が見せる（/resume）→ 結びは見ていた端末のまま → 見ていた端末が離れても見ていた端末のまま →
            #    新しい会話を見せる端末が 2 本でも［切り替える］は見ていた端末に結ぶ
            term2 = s2a_api(port, "POST", "/api/term/open", {"kind": "claude", "projectId": project})["term"]
            tid2, u0 = term2["id"], term2["session"]
            inject(s0, s1, s2, s4, u0)
            pick(u0)
            page.wait_for_function("(id) => window.__office.debug.keyBound()?.term === id", arg=tid2, timeout=15000)
            s1c_clear(port, tid, f"/resume {u0}")              # 先に開いた端末（一覧の先頭）も同じ会話へ
            s1c_wait_session(port, tid, s0)
            holds(u0, tid2, "同じ会話を 2 本の端末が見せたら、見ていた端末から先に開いた端末へ結び直した")
            assert not notice(), "見ていた端末はまだその会話なのに 1 行が出た"
            s1c_clear(port, tid2)                               # 見ていた端末が別の会話へ
            s5 = s1c_wait_session(port, tid2, u0)[0]["session"]
            wait_notice("見ていた端末が別の会話へ移ったのに 1 行が出ない")
            holds(u0, tid2, "見ていた端末が別の会話へ移ったら、その会話を見せる先に開いた端末へ結び直した")
            s1c_clear(port, tid, f"/resume {s5}")              # 先に開いた端末も新しい会話へ（同じ会話を見せる端末が 2 本）
            s1c_wait_session(port, tid, u0)
            # 画面が先に開いた端末の移動を知った（新しい会話はまだ一覧に無い＝開いた端末の一覧に先に開いた端末の行が出る）
            page.wait_for_selector(f'#app-open-term-list button[data-term-id="{tid}"]', timeout=15000)
            inject(s0, s1, s2, s4, u0, s5)
            wait_notice("新しい会話が一覧に現れたら 1 行が消えた")
            page.click("#app-term-moved-go")
            wait_selected(s5, "［切り替える］で一覧に居る新しい会話を選ばない")
            holds(s5, tid2, "［切り替える］で、新しい会話を見せる先に開いた端末へ結んだ")
            if page.evaluate("() => document.querySelector('#app-terminal').hidden"):
                page.click("#app-terminal-toggle")
            page.wait_for_function("(id) => !document.querySelector('#app-terminal').hidden"
                                   " && document.querySelector('#app-terminal .cpxt:not([hidden])')?.dataset.term === id",
                                   arg=tid2, timeout=10000)
            assert shown_term() == tid2, f"中央の端末が見ていた端末でない: {shown_term()}"
            assert not boss_posts(seen, "/api/instruct"), f"追従の間に指示を送った: {boss_posts(seen, '/api/instruct')}"
            print("  ✓ R144-M3-S1c 同じ会話を 2 本の端末が見せても、見ていた端末が離れても、結びは見ていた端末のまま・"
                  "［切り替える］は新しい会話を見せる端末が 2 本でも見ていた端末に結ぶ・指示は 0 件")
        finally:
            try:
                for t in s2a_api(port, "GET", "/api/term/list")["terms"]:
                    s2a_api(port, "POST", "/api/term/close", {"id": t["id"]})
            except Exception as exc:  # noqa: BLE001 — 片づけの失敗は理由を添えて続ける
                errors.append(f"S1c の端末の片づけ: {type(exc).__name__}")
            errors.extend(page_errors)
            context.close()
            proc.terminate()
            proc.wait(timeout=5)


def main_term_follow():
    """`--only-term-follow`: R144-M3-S1c の節だけを回す（守りの変異を当てて赤を確かめる検査用・自分の daemon・一時 home）。"""
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=SWIFTSHADER)
        try:
            check_term_follow(browser, world, errors)
        finally:
            browser.close()
    assert not errors, "ブラウザのエラー: " + " | ".join(errors[:8])
    print("  ✓ console.error / pageerror 0")
    return 0


def main_new_session():
    """`--only-new-session`: R144-M3-S2a の節だけを回す（守りの変異を当てて赤を確かめる検査用・自分の daemon・一時 home）。"""
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=SWIFTSHADER)
        try:
            check_new_session(browser, world, errors)
        finally:
            browser.close()
    assert not errors, "ブラウザのエラー: " + " | ".join(errors[:8])
    print("  ✓ console.error / pageerror 0")
    return 0


# ── R144-M3-S2b-1: 場所の札と R2-7（「閉じた」の表示・正本= docs/session-identity.md 14 節）──────────────────────────────
# 選んだ会話の見出しに場所の札と 1 行（理由＋次の一手）。取るのは選んだ Claude の会話だけ（Codex は出さない）・画面が見えている間だけ・
# 5 秒おき・固定時刻の頁は取らない。取れない・断られた答えは札を出さない（送信欄はそのまま）。R2-7: 「閉じた」＝一覧に無い かつ free の
# ときだけ送信欄を隠す（片方では隠さない）。頁の fetch を包んで答えを決める（本物の応答でない答えはブラウザの「Failed to load resource」を
# 出さない）＝最初は本物の常駐へ通す（OFFICE_AGENTS_CLI=0＝一覧の照会を止めてある＝「確かめられない」の 1 行）。
# 見直し 1 回目: 走っている取り寄せの数（__placeInflight・最大 __placeMax）を数える＝照会を重ねない／hold＝返事を手で渡す（__placeRelease）。
PLACE_HOOK = """() => {
  if (window.__placeHooked) return;
  Object.assign(window, { __placeHooked: true, __placeMode: "pass", __placeAnswer: null, __placeCalls: [],
    __placeInflight: 0, __placeMax: 0, __placeHeld: [] });
  const real = window.fetch.bind(window);
  const json = (body, status) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const track = (p) => {
    window.__placeInflight += 1;
    window.__placeMax = Math.max(window.__placeMax, window.__placeInflight);
    const done = () => { window.__placeInflight -= 1; };
    p.then(done, done);
    return p;
  };
  window.__placeRelease = (answer) => window.__placeHeld.splice(0).map((resolve) => resolve(json(answer, 200))).length;
  window.fetch = (input, init) => {
    const url = typeof input === "string" ? input : (input && input.url) || "";
    if (!url.includes("/api/term/verdict")) return real(input, init);
    const q = new URLSearchParams(url.split("?")[1] || "");
    const headers = (init && init.headers) || {};
    window.__placeCalls.push({ kind: q.get("kind"), sid: q.get("session"), local: headers["X-Office-Local"] || null,
      t: performance.now() });
    const mode = window.__placeMode;
    if (mode === "pass") return track(real(input, init));
    if (mode === "offline") return track(Promise.reject(new TypeError("offline")));
    if (mode === "hold") return track(new Promise((resolve) => window.__placeHeld.push(resolve)));
    const deny = mode === "deny";
    return track(Promise.resolve(json(deny ? { ok: false, error: "cross-site request blocked" } : window.__placeAnswer, deny ? 403 : 200)));
  };
}"""
PLACE_SHOWN = """() => { const t = document.querySelector('#app-place'), l = document.querySelector('#app-place-line');
  const s = document.querySelector('#app-state');
  return { tag: t.hidden ? null : t.textContent, place: t.dataset.place || "", line: l.hidden ? null : l.textContent,
    lead: document.querySelector('#app-place-lead').hidden ? null : document.querySelector('#app-place-lead').textContent,
    why: document.querySelector('#app-place-why').textContent, next: document.querySelector('#app-place-next').textContent,
    bundle: l.dataset.bundle || "", compose: !document.querySelector('#app-compose').hidden,
    jump: !document.querySelector('#app-jump').hidden, state: s.hidden ? null : s.textContent,
    live: Boolean(document.querySelector('#app-activity .act-live')) }; }"""


def place_answer(answer, where="", reason="", status="idle"):
    return {"answer": answer, "action": "none", "termId": None, "where": where, "status": status, "reason": reason, "ageSec": 0}


def check_place(browser, world, errors):
    """R144-M3-S2b-1 の節（上の見出しの全部）。自分の daemon（一時 HOME・一覧の照会は止めてある）で回す。"""
    sid, cx = "sess-fixture-0007", "cx-00000901-0000-4000-8000-000000000901"
    with tempfile.TemporaryDirectory(prefix="app-smoke-place-") as temp:
        home = pathlib.Path(temp)
        port = free_port()
        proc = start_server(port, home, {"OFFICE_AGENTS_CLI": "0", "OFFICE_IDENTITY": "0", "OFFICE_SOURCES_CODEX": "0"})
        context = browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
        page_errors = []
        try:
            current = {"world": roster_with(world, cx)}
            page = context.new_page()
            configure(page, current["world"], page_errors, [])
            page.unroute("**/api/office*")
            page.route("**/api/office*", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                     body=json.dumps(current["world"], ensure_ascii=False)))
            page.unroute("**/api/term/verdict*")            # この節は頁の fetch を包んで決める（最初の回は本物の常駐へ）
            page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); "
                                 "localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
            page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
            page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
            page.evaluate(PLACE_HOOK)

            def inject(w):
                current["world"] = w
                page.evaluate("w => window.__office.inject(w)", w)

            def pick(s):
                assert page.evaluate("(s) => window.__office.debug.select(s)", s), f"選べない: {s}"

            def say(answer, mode="answer", refresh=True):
                """答えを決める。refresh＝すぐ取り直させる（試験の待ちを縮める）・偽なら次の 5 秒おきの取り直しを待つ。"""
                page.evaluate("([a, m, r]) => { window.__placeAnswer = a; window.__placeMode = m; "
                              "if (r) window.__office.debug.placeRefresh(); }", [answer, mode, refresh])

            def shown():
                return page.evaluate(PLACE_SHOWN)

            def wait_for(check, why, timeout=12.0):
                end, got = time.monotonic() + timeout, None
                while time.monotonic() < end:
                    got = shown()
                    if check(got):
                        return got
                    page.wait_for_timeout(200)
                raise AssertionError(f"{why}: {got}")

            def calls():
                return page.evaluate("() => window.__placeCalls.slice()")

            # 目視の写し（任意）: APP_SMOKE_PLACE_SHOT にリポジトリの外のフォルダを渡したときだけ中央の列を撮る
            shot_dir = os.environ.get("APP_SMOKE_PLACE_SHOT", "")
            shoot = bool(shot_dir) and os.path.isabs(shot_dir) and not pathlib.Path(shot_dir).resolve().is_relative_to(ROOT)

            def snap(name):
                if shoot:
                    page.locator(".app-center").screenshot(path=str(pathlib.Path(shot_dir) / f"place_{name}.png"))

            # 1) 本物の常駐へ通す回: 札を取るのは選んだ会話・X-Office-Local つき・一覧の照会が止めてある＝「確かめられない」の 1 行（札なし）
            pick(sid)
            got = wait_for(lambda s: s["bundle"] == "unknown", "本物の常駐の答え（確かめられない）が 1 行に出ない")
            assert got["tag"] is None and got["compose"] and got["lead"] == "確かめられない", got
            assert got["why"].startswith("いま確かめられません"), got
            seen = calls()
            assert seen and all(c["kind"] == "claude" and c["local"] == "1" for c in seen), seen
            assert seen[-1]["sid"] == sid, seen
            print("  ✓ R144-M3-S2b-1 選んだ Claude の会話だけ札を取る（X-Office-Local つき・本物の常駐の答え＝確かめられないの 1 行・札なし）")

            # 2) 外で動いている会話: 札と 1 行（理由＋次の一手）・送信欄は出たまま／here・hosted は札だけ／待てば通るの 1 行
            say(place_answer("elsewhere", "tmux"))
            got = wait_for(lambda s: s["tag"] == "tmux の窓", "elsewhere/tmux の札が出ない")
            assert (got["place"], got["lead"], got["bundle"], got["compose"]) == ("tmux", "別の所で動いている", "elsewhere", True), got
            assert got["why"] == "この会話は tmux の窓で動いています。ここからは止めません。", got
            assert got["next"].startswith("その窓で /model を開き、s（このセッションだけ）を押す"), got
            snap("tmux")
            for answer, text in ((place_answer("here", status="busy"), "アプリの端末"), (place_answer("hosted"), "アプリの窓（型 A）")):
                say(answer)
                got = wait_for(lambda s, t=text: s["tag"] == t, f"{text} の札が出ない")
                assert got["line"] is None and got["compose"], got
            say(place_answer("unknown", reason="not_listed_yet"))
            got = wait_for(lambda s: s["bundle"] == "wait", "待てば通るの 1 行が出ない")
            assert got["tag"] is None and got["lead"] == "待てば通る" and got["why"] == "起動したばかりです。数秒待ってください。", got
            print("  ✓ R144-M3-S2b-1 tmux の窓＝札と「別の所で動いている・理由・次の一手（/model → s）」・アプリの端末／アプリの窓（型 A）は札だけ・"
                  "起動したばかり＝待てば通るの 1 行")

            # 3) 取れない・断られた答えは札を出さない（拒否は判定だけ・表示は保つ＝送信欄はそのまま）
            for mode in ("offline", "deny"):
                say(place_answer("elsewhere", "tmux"))
                wait_for(lambda s: s["tag"] == "tmux の窓", "札が出ない")
                say(None, mode, refresh=False)              # 次の 5 秒おきの取り直しで取れない＝前の札を残さない
                got = wait_for(lambda s: s["tag"] is None and s["line"] is None, f"{mode} の答えで前の札を残した")
                assert got["compose"], got
            say(place_answer("elsewhere", "tmux"))
            wait_for(lambda s: s["tag"] == "tmux の窓", "札が出ない")
            say(place_answer("bogus"))
            got = wait_for(lambda s: s["tag"] is None and s["line"] is None, "読めない答えで札を出した")
            assert got["compose"], got
            print("  ✓ R144-M3-S2b-1 取れない（通信の失敗）・断られた（403）・読めない答えは札も 1 行も出さない・送信欄はそのまま")

            # 3b) 照会は同時に 1 本（見直し 1 回目）: A の照会の最中に B を選んでも、A が終わるまで B の照会を起こさない。A の答えは B に
            #     出さない・A が終わった後の次の毎秒で B を取る
            other = "sess-fixture-0009"
            page.evaluate("() => { window.__placeMax = window.__placeInflight; }")
            say(place_answer("elsewhere", "tmux"), "hold")             # 次の取り寄せの返事を止めておく（手で渡す）
            end = time.monotonic() + 8
            while page.evaluate("() => window.__placeHeld.length") == 0:
                assert time.monotonic() < end, "止めた取り寄せが起きない"
                page.wait_for_timeout(100)
            n = len(calls())
            pick(other)
            page.wait_for_timeout(2500)                                # 毎秒のループが 2 回以上回る
            late = [c for c in calls()[n:] if c["sid"] == other]
            most = page.evaluate("() => window.__placeMax")
            assert not late and most == 1, f"照会を重ねた（前の照会の最中に今の会話を取った）: {late} 最大 {most} 本"
            say(place_answer("hosted"), refresh=False)                 # 今の会話（B）の答え＝次の取り寄せから
            assert page.evaluate("(a) => window.__placeRelease(a)", place_answer("elsewhere", "tmux")) == 1
            end = time.monotonic() + 8
            while True:
                got = shown()
                assert got["tag"] != "tmux の窓", f"選び直す前の会話の答えを今の会話に出した: {got}"
                if got["tag"] == "アプリの窓（型 A）":
                    break
                assert time.monotonic() < end, f"前の照会が終わった後に今の会話を取らない: {got}"
                page.wait_for_timeout(100)
            after = calls()[n:]
            assert after and all(c["sid"] == other for c in after), after
            assert page.evaluate("() => window.__placeMax") == 1, "照会を重ねた"
            print("  ✓ R144-M3-S2b-1 照会は同時に 1 本（A の照会の最中に B を選んでも A が終わるまで起こさない・A の答えは B に出さない・"
                  "終わった後の毎秒で B を取る）")

            # 4) Codex の会話は札を取らない（U6 の後）
            pick(cx)
            before = len([c for c in calls() if c["sid"] == cx])
            page.wait_for_timeout(2500)
            assert before == 0 and not [c for c in calls() if c["sid"] == cx], "Codex の会話の札を取った"
            assert shown()["tag"] is None
            print("  ✓ R144-M3-S2b-1 Codex の会話は札を取らない・出さない")

            # 5) R2-7: 一覧にある free は何も言わない → 一覧から消えた（最後の姿で選びを保つ・確かめられない間は送信欄を出したまま・
            #    写しは動いている印を出さない）→ free＝「閉じた」・送信欄と状態の札を隠す → elsewhere／取れない答えでは隠さない →
            #    一覧に戻れば最後の姿を外す。選んだ会話は作業中にしておく（見直し 1 回目＝写しが「作業中 · 経過」と考え中を出し続けた）
            pick(sid)
            working = deepcopy(current["world"])
            for row in working["roster"] + working.get("employees", []):
                if row.get("session") == sid:
                    row["state"] = "working"
            inject(working)
            say(place_answer("free"))
            page.wait_for_timeout(2500)
            got = shown()
            assert got["tag"] is None and got["line"] is None and got["compose"], f"一覧にある free で閉じたと言った: {got}"
            assert (got["state"] or "").startswith("作業中") and got["live"], f"作業中の会話に状態の札・考え中が出ない（この節の前提）: {got}"
            say(place_answer("unknown", reason="query"))
            wait_for(lambda s: s["bundle"] == "unknown", "確かめられないの 1 行が出ない")
            without = deepcopy(working)
            without["roster"] = [p for p in without["roster"] if p["session"] != sid]
            without["employees"] = [e for e in without.get("employees", []) if e.get("session") != sid]
            inject(without)
            page.wait_for_timeout(500)
            assert selected(page) == sid and page.evaluate("() => window.__office.debug.left()") == sid, \
                f"一覧から消えた会話の選びを保たない: {selected(page)}"
            got = shown()
            assert got["compose"], f"一覧に無いだけ（外で動いている）で送信欄を隠した: {got}"
            assert not got["live"] and not (got["state"] or "").startswith("作業中"), f"一覧の外の写しが作業中・考え中のまま: {got}"
            say(place_answer("free"))
            got = wait_for(lambda s: s["tag"] == "閉じた", "一覧に無い かつ free なのに「閉じた」と言わない")
            assert (got["place"], got["compose"], got["jump"]) == ("ended", False, False), got
            assert got["why"] == "この会話はどこでも動いていません。" and got["bundle"] == "ended", got
            assert got["state"] is None and not got["live"], f"閉じた会話に状態の札か考え中を出した: {got}"
            snap("ended")
            say(place_answer("elsewhere", "tmux"))
            got = wait_for(lambda s: s["tag"] == "tmux の窓", "一覧に無い elsewhere の札が出ない")
            assert got["compose"], f"一覧に無いだけ（外で動いている）で送信欄を隠した: {got}"
            say(None, "offline")
            got = wait_for(lambda s: s["tag"] is None, "取れない答えで札が残った")
            assert got["compose"], f"一覧に無い かつ 取れない答えで送信欄を隠した: {got}"
            say(place_answer("free"))
            wait_for(lambda s: s["tag"] == "閉じた", "free に戻しても「閉じた」と言わない")
            inject(roster_with(world, cx))
            got = wait_for(lambda s: s["tag"] is None and s["compose"], "一覧に戻った会話を閉じたと言い続けた")
            assert page.evaluate("() => window.__office.debug.left()") is None, "一覧に戻った会話の最後の姿を外さない"
            print("  ✓ R144-M3-S2b-1 R2-7「閉じた」は一覧に無い かつ free のときだけ（送信欄と「ターミナルを前へ」と状態の札を隠す）・一覧にある free・"
                  "一覧に無い elsewhere・取れない答えでは隠さない・一覧に戻れば外す・一覧の外の写しは作業中・考え中を出さない")

            # 6) 画面が見えていない間は取らない・見えたら取り直す／同じ会話は 5 秒おき
            say(place_answer("elsewhere", "tmux"))
            wait_for(lambda s: s["tag"] == "tmux の窓", "札が出ない")
            page.evaluate("() => { Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true }); }")
            page.wait_for_timeout(1200)
            n = len(calls())
            page.wait_for_timeout(6500)
            assert len(calls()) == n, f"画面が見えていない間に札を取った: {len(calls()) - n} 回"
            page.evaluate("() => { delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); }")
            page.wait_for_timeout(11500)
            mine = [c["t"] for c in calls()[n:] if c["sid"] == sid]
            assert len(mine) >= 2, f"見えるようになっても取り直さない: {mine}"
            gaps = [b - a for a, b in zip(mine, mine[1:])]
            assert all(4500 <= g <= 7500 for g in gaps), f"同じ会話を 5 秒おきに取らない: {gaps}"
            print(f"  ✓ R144-M3-S2b-1 画面が見えていない間は取らない・見えたら取り直す・同じ会話は 5 秒おき（{[round(g) for g in gaps]} ms）")

            # 7) 固定時刻の頁は札を取らない（既定の golden は変わらない）
            fixed = context.new_page()
            hits = []

            def count_verdict(route):
                hits.append(route.request.url)
                route.fulfill(status=200, content_type="application/json", body="{}")
            configure(fixed, current["world"], page_errors, [])
            fixed.route("**/api/term/verdict*", count_verdict)
            fixed.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11&t=3.2")
            fixed.wait_for_function("window.__office && window.__office.ready", timeout=30000)
            # 固定時刻の頁は毎秒のループが回らない＝ループに依らず札の口そのものを回して、自分で取らないことを見る
            assert fixed.evaluate("(s) => window.__office.debug.select(s)", sid), f"固定時刻の頁で選べない: {sid}"
            fixed.evaluate("() => { window.__office.debug.placeRefresh(); window.__office.debug.placeTick(); "
                           "window.__office.debug.placeTick(); }")
            fixed.wait_for_timeout(2500)
            assert not hits and fixed.locator("#app-place").is_hidden() and fixed.locator("#app-place-line").is_hidden(), hits
            gone = deepcopy(current["world"])
            gone["roster"] = [p for p in gone["roster"] if p["session"] != sid]
            gone["employees"] = [e for e in gone.get("employees", []) if e.get("session") != sid]
            fixed.evaluate("w => window.__office.inject(w)", gone)
            assert fixed.evaluate("() => window.__office.debug.left()") is None and selected(fixed) != sid, \
                f"固定時刻の頁で一覧から消えた会話を最後の姿で保った: {selected(fixed)}"
            fixed.close()
            print("  ✓ R144-M3-S2b-1 固定時刻の頁は札を取らない・出さない・一覧から消えた会話を保たない（今までどおり一覧の先頭へ）")
        finally:
            errors.extend(page_errors)
            context.close()
            proc.terminate()
            proc.wait(timeout=5)


def main_place():
    """`--only-place`: R144-M3-S2b-1 の節だけを回す（守りの変異を当てて赤を確かめる検査用・自分の daemon・一時 home）。"""
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=SWIFTSHADER)
        try:
            check_place(browser, world, errors)
        finally:
            browser.close()
    assert not errors, "ブラウザのエラー: " + " | ".join(errors[:8])
    print("  ✓ console.error / pageerror 0")
    return 0


def room_mode(page):
    return page.evaluate("""() => {
      const v = window.__office.debug.appRoomMode;
      return typeof v === 'function' ? v() : v;
    }""")


def guard_room_storage(page):
    """既定と逆の保存値を置き、固定時刻・デモでの読み書きも検出する。R135: 大きく開いた形の記憶（aioffice.app.wide）も同じ扱い。"""
    page.add_init_script("""
      (() => {
        const keys = ['aioffice.app.room', 'aioffice.app.pip', 'aioffice.app.wide'];
        const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
        set.call(localStorage, keys[0], 'pixel');
        set.call(localStorage, keys[1], '0');
        set.call(localStorage, keys[2], '1');
        window.__appSmokeStorageCalls = [];
        window.__appSmokeStorageSnapshot = () => keys.map(k => get.call(localStorage, k));
        Storage.prototype.getItem = function(k) {
          if (this === localStorage && keys.includes(k)) window.__appSmokeStorageCalls.push(['get', k]);
          return get.call(this, k);
        };
        Storage.prototype.setItem = function(k, v) {
          if (this === localStorage && keys.includes(k)) window.__appSmokeStorageCalls.push(['set', k]);
          return set.call(this, k, v);
        };
      })();
    """)


def assert_room_storage_untouched(page, label):
    assert page.evaluate("window.__appSmokeStorageSnapshot()") == ["pixel", "0", "1"], \
        f"{label}で部屋・小窓・大きく開いた形の保存値を上書きした"
    assert page.evaluate("window.__appSmokeStorageCalls") == [], \
        f"{label}で部屋・小窓・大きく開いた形の保存値を読み書きした"


# ── R135（本人 2026-11-15「オフィスの様子は余白がすごい。ウィンドウいっぱいに」「ウィンドウを上手に開き直したり、見せ方をもっと上手に」）──
ROOM_HIDE = """(on) => document.querySelectorAll('#app-room .app-room-pip, #app-room .app-room-pip-show, #app-room .app-room-labels')
    .forEach((n) => { n.style.visibility = on ? 'hidden' : ''; })"""
ROOM_MEASURE = """() => {
  const host = document.querySelector('#app-room'), r = host.getBoundingClientRect();
  const ids = (window.__office.debug.world()?.agents || []).map((a) => a.session || a.id);
  const pts = ids.map((id) => window.__office.debug.agentPoint(id)).filter((p) => p && Number.isFinite(p.left) && Number.isFinite(p.top));
  const xs = pts.map((p) => p.left), ys = pts.map((p) => p.top);
  const c = [...host.querySelectorAll(':scope > .app-room-layer canvas')].find((n) => n.getClientRects().length);
  const cr = c ? c.getBoundingClientRect() : null;
  const ix = cr ? Math.max(0, Math.min(r.right, cr.right) - Math.max(r.left, cr.left)) : 0;
  const iy = cr ? Math.max(0, Math.min(r.bottom, cr.bottom) - Math.max(r.top, cr.top)) : 0;
  return { w: r.width, h: r.height, n: ids.length, m: pts.length, mode: window.__office.debug.appRoomMode(),
    span: pts.length ? Math.max((Math.max(...xs) - Math.min(...xs)) / r.width, (Math.max(...ys) - Math.min(...ys)) / r.height) : 0,
    inside: pts.every((p) => p.left >= 0 && p.left <= r.width && p.top >= 0 && p.top <= r.height),
    fx: ix / r.width, fy: iy / r.height, bg: getComputedStyle(host).backgroundColor };
}"""


def room_fill(page, label, min_span=0.8, pixel_area=0.0):
    """R135: 部屋が窓を埋める。人（胸の点）は全員窓の中・人の広がりが窓の幅か高さの min_span 以上（以前の 3D は部屋全体を収めて
    下に余白を足した構図＝人が窓の 7 割台に小さく集まった）。3D は地の色でない画素の外接矩形が窓の幅と高さの 9 割以上、ドット絵は
    部屋の絵（canvas）が窓の幅か高さの 9 割以上を覆う（pixel_area を渡すと面積でも見る＝大きく開いた窓は全部）。測った値を返す。"""
    import io
    from PIL import Image
    m = page.evaluate(ROOM_MEASURE)
    assert m["n"] and m["m"] == m["n"], f"{label}: 部屋の人の照準が足りない: {m}"
    assert m["inside"], f"{label}: 窓の外に切れた人が居る（人と机は切らない）: {m}"
    assert m["span"] >= min_span, f"{label}: 人が窓に対して小さい（広がり {m['span']:.0%} < {min_span:.0%}）: {m}"
    if m["mode"] == "3d":
        page.evaluate(ROOM_HIDE, True)
        try:
            png = page.locator("#app-room").screenshot()
        finally:
            page.evaluate(ROOM_HIDE, False)
        im = Image.open(io.BytesIO(png)).convert("RGB")
        W, H = im.size
        px = im.load()
        bg = [int(v) for v in re.findall(r"\d+", m["bg"])[:3]]
        x0, y0, x1, y1 = W, H, -1, -1
        for y in range(1, H - 1, 2):
            for x in range(1, W - 1, 2):
                p = px[x, y]
                if max(abs(p[0] - bg[0]), abs(p[1] - bg[1]), abs(p[2] - bg[2])) > 14:
                    x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
        m["fx"], m["fy"] = ((x1 - x0 + 2) / W, (y1 - y0 + 2) / H) if x1 >= 0 else (0, 0)
        assert min(m["fx"], m["fy"]) >= 0.9, f"{label}: 3D の部屋が窓を埋めない（地でない画素の外接矩形 {m['fx']:.0%}×{m['fy']:.0%}）"
    else:
        assert max(m["fx"], m["fy"]) >= 0.9, f"{label}: ドット絵の部屋が窓を埋めない（{m['fx']:.0%}×{m['fy']:.0%}）"
        assert m["fx"] * m["fy"] >= pixel_area, f"{label}: ドット絵の部屋が窓の面積の {pixel_area:.0%} を覆わない（{m['fx']:.0%}×{m['fy']:.0%}）"
    return m


def wide_state(page):
    return page.evaluate("""() => { const box = (n) => { const r = n.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)]; };
      const b = document.querySelector('#app-room-expand');
      return { wide: window.__office.debug.roomWide(), cls: document.querySelector('.app-shell').classList.contains('room-wide'),
        centerInert: !!document.querySelector('.app-center').inert, details: box(document.querySelector('#app-details')),
        center: box(document.querySelector('.app-center')), room: box(document.querySelector('#app-room')), people: box(document.querySelector('#app-people')),
        text: b.textContent, pressed: b.getAttribute('aria-pressed'), iw: innerWidth, ih: innerHeight }; }""")


def configure(page, payload, errors, activity_calls, status_board=None):
    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
    page.on("console", lambda msg: errors.append(f"console.error: {msg.text}")
            if msg.type == "error" else None)
    page.route("**/api/office*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False)))
    status = (json.dumps(status_board) if status_board is not None else
              (ROOT / "tests" / "fixtures" / "status_board" / "basic.json").read_text(encoding="utf-8"))
    page.route("**/api/status_board*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=status))

    def activity_route(route):
        activity_calls.append(route.request.url)
        sid = parse_qs(urlparse(route.request.url).query).get("session", [""])[0]
        if sid.startswith("bot-"):
            # R128: Bot の記録は本物の daemon の bot- の枝（口の記録 <id>.log.jsonl）から読む＝差し替えない
            return route.continue_()
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "ok": True, "rows": ACTIVITY_BY_SESSION.get(sid, ACTIVITY), "cur": {"off": 4, "h": "app-smoke"},
            "beg": {"off": 0, "h": "app-smoke", "i": 0},
            "top": True, "gap": False, "reset": True}))

    page.route("**/api/session/activity*", activity_route)
    # R144-M3-S2b-1: 場所の札の口は既定で「答えが無い」（ok:false・200＝ブラウザの「Failed to load resource」を出さない）＝札は出ない。
    # 常駐（本物の claude agents --json）へ通さない＝ほかの節の画面を札で揺らさない。札を見る節（check_place）は頁の fetch を包んで決める
    page.route("**/api/term/verdict*", lambda route: route.fulfill(
        status=200, content_type="application/json", body='{"ok": false, "error": "not_routed"}'))


def check_usage(page):
    rows = page.locator("#app-usage-open .app-usage-row")
    rows.last.wait_for()
    assert rows.locator(".app-usage-summary").all_text_contents() == [
        "Claude 5 時間 100%・週 61%", "Codex 週 80%"]
    assert "使えません（2 時間後に戻る）" in rows.first.inner_text()
    assert "戻るのは 2 時間後" in rows.last.inner_text() and "20分前の値" in rows.last.inner_text()
    assert rows.locator(".app-progress i").evaluate_all("bars => bars.map(b => b.style.width)") == ["61%", "80%"]
    color = rows.last.locator(".app-usage-summary > span").evaluate("e => getComputedStyle(e).color")
    assert color == "rgb(194, 65, 12)", f"使用率 80% の文字が注意の色でない: {color}"
    assert rows.last.locator(".app-progress i").evaluate("e => getComputedStyle(e).backgroundColor") == color
    assert rows.first.locator(".app-progress i").evaluate("e => getComputedStyle(e).backgroundColor") != color
    assert page.locator("#app-usage-empty").is_hidden()


def computed_design(page):
    """表示中の実スタイルを検査し、CSS のコメントだけで通る門にしない。"""
    result = page.evaluate("""() => {
      const root = document.querySelector('.ui-app');
      const visible = (e) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
      const bad = [];
      const neutral = new Set(['rgb(228, 224, 216)', 'rgb(238, 235, 229)',
        'rgb(217, 212, 203)', 'rgba(0, 0, 0, 0)', 'transparent']);
      for (const e of [root, ...root.querySelectorAll('*')]) {
        if (!visible(e)) continue;
        const s = getComputedStyle(e);
        if (/gradient/i.test(s.backgroundImage)) bad.push('gradient:' + e.className);
        if (s.boxShadow !== 'none') bad.push('shadow:' + e.className);
        const uniformBorder = ['Top', 'Right', 'Bottom'].every((side) =>
          s['border' + side + 'Width'] === s.borderLeftWidth &&
          s['border' + side + 'Color'] === s.borderLeftColor &&
          s['border' + side + 'Style'] === s.borderLeftStyle);
        // 四辺が同じボタン枠は帯ではない。左だけ違う色/幅の罫を見張る。
        if (!uniformBorder && (parseFloat(s.borderLeftWidth) > 1 ||
            (parseFloat(s.borderLeftWidth) > 0 && !neutral.has(s.borderLeftColor)))) {
          bad.push('left-band:' + e.className);
        }
        for (const pseudo of ['::before', '::after']) {
          const p = getComputedStyle(e, pseudo), width = parseFloat(p.width);
          if (p.content !== 'none' && p.content !== 'normal' && width > 0 && width <= 6 &&
              parseFloat(p.height) > 16 && !neutral.has(p.backgroundColor)) bad.push('pseudo-band:' + e.className);
        }
      }
      const cards = [...root.querySelectorAll('.app-card')].filter(visible).map((e) => {
        const s = getComputedStyle(e);
        return { radius: parseFloat(s.borderTopLeftRadius), bg: s.backgroundColor, border: s.borderTopColor };
      });
      return { bad, cards, bg: getComputedStyle(root).getPropertyValue('--a-bg').trim(),
        ink: getComputedStyle(root).getPropertyValue('--a-ink').trim() };
    }""")
    assert not result["bad"], f"禁止された見た目: {result['bad'][:8]}"
    assert result["cards"], "白い状況カードがない"
    for card in result["cards"]:
        assert 14 <= card["radius"] <= 16, f"カードの角丸が見本から外れた: {card}"
        assert card["bg"] == "rgb(255, 255, 255)", f"カードが白でない: {card}"
        assert card["border"] == "rgb(228, 224, 216)", f"カードの罫が見本と異なる: {card}"
    assert result["bg"].lower() == "#f7f6f3", result
    assert result["ink"].lower() == "#1c1b19", result


def live_bot_rows(port, sessions, pred, timeout=20.0):
    """本物の daemon の /api/office から Bot の行（employees・roster）を取る。走査（SWR・キャッシュ 2 秒）が口のファイルの変化を拾うまで取り直す。"""
    end = time.monotonic() + timeout
    while True:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/office", headers={"X-Office-Local": "1"})
        live = json.loads(urllib.request.urlopen(req, timeout=5).read())
        emps = [e for e in live.get("employees", []) if e.get("session") in sessions]
        if len(emps) == len(sessions) and all(pred(e) for e in emps):
            return emps, [r for r in live.get("roster", []) if r.get("session") in sessions]
        assert time.monotonic() < end, f"/api/office に Bot の行が出ない: {emps}"
        time.sleep(0.25)


def check_bot_panel(page, home, port, world, errors):
    """R128 #4: ⚙ の Bot パネル（本物の daemon の /api/door/*・この一時 home の口）。断り（口の文が欄の下に残る）→ 追加 → 一覧
    → 登録コマンドのコピー → 消音（画面の通知を出さない・あなたの番には出る）→ 削除（2 回押し・状態と記録も消える）。
    Bot の名前は文字のまま（HTML にしない）・コピーするコマンドは valid_id を通った id だけ・禁止の見た目（左の帯・影・グラデーション）が無い。"""
    import shlex
    if str(ROOT / "server") not in sys.path:
        sys.path.insert(0, str(ROOT / "server"))
    import office_door
    ledger = lambda: (json.loads(office_door.ledger_path(home).read_text(encoding="utf-8")).get("bots", {})  # noqa: E731
                      if office_door.ledger_path(home).exists() else {})
    poison = "<img src=x onerror=p=1>"
    page.evaluate("""() => { window.__copied = [];
      Object.defineProperty(navigator, 'clipboard', { configurable: true,
        value: { writeText: async (t) => { window.__copied.push(String(t)); } } }); }""")
    page.locator("#btn-settings").click()
    page.wait_for_selector("#modal .mbots .mbotform", timeout=10000)
    page.wait_for_function("() => (document.querySelector('#modal .mbots > .mnote')?.textContent || '').startsWith('Bot はまだいません')",
                           timeout=10000)
    head = page.evaluate("() => document.querySelector('#modal .mbots .msub')?.textContent")
    assert head == "Bot", f"設定に Bot の節の見出しが無い: {head!r}"
    computed_design(page)                                           # 禁止の見た目（左の帯・影・グラデーション）が節に無い
    form = page.locator("#modal .mbotform")
    inputs = form.locator("input")
    assert inputs.count() == 3, "追加の欄が id・名前・役の 3 つでない"
    # 口の断り（形の違う id）: サーバーが 400 と口の文を返し、文が欄の下に残る。ブラウザはこの 400 を console.error に 1 行出す
    # ＝この 1 回だけを URL で確かめて数えない（それ以外の console.error は今までどおり最後に赤）
    before, urls = len(errors), []
    on_console = lambda m: urls.append((m.location or {}).get("url", "")) if m.type == "error" else None  # noqa: E731
    page.on("console", on_console)
    inputs.nth(0).fill("Panel Bot")
    inputs.nth(1).fill("x")
    form.locator("button[type=submit]").click()
    page.wait_for_function("""() => { const e = document.querySelector('#modal .mboterr');
        return e && !e.hidden && e.textContent.includes('英小文字'); }""", timeout=10000)
    end = time.monotonic() + 5
    while len(errors) == before and time.monotonic() < end:
        page.wait_for_timeout(100)
    page.remove_listener("console", on_console)
    expected = errors[before:]
    assert len(expected) == 1 and "status of 400" in expected[0] and urls and all(u.endswith("/api/door/bot/add") for u in urls), \
        f"断りの 400 以外の console.error が出た: {expected} {urls}"
    del errors[before:]
    assert "Panel Bot" not in json.dumps(ledger(), ensure_ascii=False), "形の違う id を台帳に書いた"
    inputs.nth(0).fill("panel-bot")
    inputs.nth(1).fill(poison)
    inputs.nth(2).fill("見張り")
    form.locator("button[type=submit]").click()
    row = page.locator('#modal .mbot[data-bot="panel-bot"]')
    row.wait_for(timeout=10000)
    drawn = page.evaluate("""() => { const b = document.querySelector('#modal .mbots'), r = b.querySelector('.mbot[data-bot="panel-bot"]');
        return { name: r.querySelector('.mdevname').textContent, meta: r.querySelector('.mdevsub').textContent,
                 cmd: r.querySelector('.mbotcmd').textContent, html: b.querySelectorAll('img, script').length,
                 pwned: window.p === 1, err: document.querySelector('#modal .mboterr').hidden,
                 inputs: [...document.querySelectorAll('#modal .mbotform input')].map((i) => i.value) }; }""")
    assert drawn["name"] == poison and drawn["html"] == 0 and not drawn["pwned"], f"Bot の名前が文字のまま描かれていない: {drawn}"
    assert drawn["err"] and drawn["inputs"] == ["", "", ""], f"登録の後に欄と断りの文が片付かない: {drawn}"
    assert "panel-bot" in drawn["meta"] and "まだ出勤していません" in drawn["meta"], f"一覧の行の id と出勤の印が違う: {drawn}"
    assert ledger().get("panel-bot", {}).get("name") == poison and ledger()["panel-bot"].get("muted") is False, ledger()
    row.locator(".mbotcopy").click()
    page.wait_for_function("() => window.__copied.length === 1", timeout=5000)
    copied = page.evaluate("() => window.__copied[0]")
    argv = shlex.split(copied)
    assert copied == drawn["cmd"], f"コピーしたコマンドが行に見えているものと違う: {copied!r}"
    assert argv[:5] == ["claude", "mcp", "add", "aioffice-door-panel-bot", "--"] and argv[-2:] == ["--bot", "panel-bot"] \
        and argv[6].endswith("/server/mcp_office.py") and len(argv) == 9, f"登録コマンドの形が違う: {argv}"
    assert row.locator(".mbotcopy").inner_text() == "コピーしました", "コピーしたことが分からない"
    print("  ✓ R128 #4 ⚙ の Bot の節: 空の案内 → 形の違う id は口の文で断る → 追加 → 一覧（名前の毒は文字のまま）→ 登録コマンドのコピー（valid_id の id・9 語）")

    row.locator(".mbotmute").click()
    page.wait_for_function("""() => { const r = document.querySelector('#modal .mbot[data-bot="panel-bot"]');
        return r && r.querySelector('.mbotmuted') && r.querySelector('.mbotmute').textContent === '消音を解く'; }""", timeout=10000)
    assert ledger()["panel-bot"]["muted"] is True, f"消音が台帳に無い: {ledger()}"
    page.keyboard.press("Escape")
    # 消音でない Bot と並べて相談を出す → 画面の通知（tray）は消音でない Bot だけ・あなたの番には両方出る（鳴らさないだけ）
    assert office_door.add_bot("loud-bot", "見回り係", home=home)["ok"]
    for bot_id, question in (("panel-bot", "静かな相談？"), ("loud-bot", "鳴る相談？")):
        assert office_door.checkin(bot_id, "見回り中", home=home)["ok"]
        assert office_door.ask(bot_id, question, home=home)["ok"]
    sessions = {"bot-panel-bot", "bot-loud-bot"}
    emps, roster_rows = live_bot_rows(port, sessions, lambda e: bool(e.get("ask")))
    assert {e["session"]: e["muted"] for e in emps} == {"bot-panel-bot": True, "bot-loud-bot": False}, emps
    page.evaluate("""() => { window.__notes = []; window.__hid = true;
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__hid === true });
      localStorage.setItem('aioffice.iso.notify', '1');
      window.Notification = class { static permission = 'granted';
        constructor(title, opts) { window.__notes.push(opts && opts.tag); } close() {} }; }""")
    bot_world = json.loads(json.dumps(world))
    bot_world["employees"] = [*bot_world.get("employees", []), *emps]
    bot_world["roster"] = [*bot_world["roster"], *roster_rows]
    page.evaluate("w => window.__office.inject(w)", bot_world)
    seen = page.evaluate("""() => { const out = { notes: window.__notes.slice(),
        waiting: [...document.querySelectorAll('#app-attention-list .app-session-row')].map((r) => r.dataset.appSession) };
      window.__hid = false; localStorage.removeItem('aioffice.iso.notify'); return out; }""")
    assert "aioffice-attn-bot-loud-bot" in seen["notes"], f"消音でない Bot の相談で画面の通知が出ない（偽の Notification が効いていない）: {seen}"
    assert "aioffice-attn-bot-panel-bot" not in seen["notes"], f"消音の Bot の相談で画面の通知が出た: {seen}"
    assert {"bot-panel-bot", "bot-loud-bot"} <= set(seen["waiting"]), f"消音の Bot を「あなたの番」から隠した: {seen}"
    print("  ✓ R128 #4 消音: 台帳に残る → 消音の Bot の相談は画面の通知を出さない・消音でない Bot は出る・どちらもあなたの番に並ぶ")

    assert office_door.report("panel-bot", "済み", home=home)["ok"]
    assert office_door.log_path("panel-bot", home).exists()
    page.locator("#btn-settings").click()
    row = page.locator('#modal .mbot[data-bot="panel-bot"]')
    row.wait_for(timeout=10000)
    row.locator(".mbotremove").click()
    assert row.locator(".mbotremove").inner_text() == "もう一度押すと削除（状態と記録も消えます）", "削除が 1 回押しで進む（確認の段が無い）"
    time.sleep(0.3)
    assert "panel-bot" in ledger(), "1 回目の押しで削除した"
    row.locator(".mbotremove").click()
    page.wait_for_function("() => !document.querySelector('#modal .mbot[data-bot=\"panel-bot\"]')", timeout=10000)
    assert "panel-bot" not in ledger(), "2 回目の押しで台帳から外れない"
    assert not office_door.state_path("panel-bot", home).exists() and not office_door.log_path("panel-bot", home).exists(), \
        "削除で状態と記録が消えない"
    page.keyboard.press("Escape")
    assert office_door.remove_bot("loud-bot", home=home)["ok"]
    page.evaluate("w => window.__office.inject(w)", world)
    print("  ✓ R128 #4 削除: 1 回目は「もう一度押すと削除」だけ（台帳は変わらない）→ 2 回目で台帳・状態・記録が消える")


def check_desk_signs(page):
    # basic.json の ai-office は会議中の代表と着席中の別セッションが同居する。
    signs = set(page.locator(".app-island-sign:visible .app-island-name").all_text_contents())
    assert signs == {"ai-office", "ブログ編集部"}, f"着席者がいる島と看板が一致しない: {signs}"
    legend = page.locator("#app-room-legend .app-island-name").all_text_contents()
    folders = page.locator("#app-projects .app-folder-name").all_text_contents()
    assert len(legend) == 9 and set(legend) == set(folders), f"空席のプロジェクトが凡例から消えた: {legend}"


def check_room_labels(page, chosen):
    """R141-C: 一覧・部屋・設定を、固定時計の実際のボタンとポインターで往復する。"""
    page.locator("#app-search").hover()
    waiting = page.locator("#app-attention-list .app-session-row").evaluate_all(
        "rows => rows.map(r => [r.dataset.appSession, r.querySelector('.app-row-dot').textContent])")
    assert waiting and [n for _, n in waiting] == [str(i + 1) for i in range(len(waiting))]
    labels = page.locator("#app-room .app-room-label:visible")
    def visible_ids():
        return set(labels.evaluate_all("nodes => nodes.map(n => n.dataset.agent)"))

    expected = {sid for sid, _ in waiting} | {chosen}
    assert visible_ids() == expected, "既定の名札があなたの番と選択中の人に一致しない"
    check_desk_signs(page)
    for sid, number in waiting:
        assert page.locator(f'.app-room-label[data-agent="{sid}"] .app-label-number').inner_text() == number

    folder = page.locator("#app-projects .app-folder").filter(has=page.locator(".app-folder-name", has_text="ブログ編集部"))
    row = folder.locator(".app-session-row:not(.is-selected):visible").first
    sid = row.get_attribute("data-app-session")
    project = folder.locator(".app-folder-name").inner_text()
    name = row.locator(".app-row-name").inner_text()
    state = row.locator(".app-row-dot").get_attribute("aria-label")
    row.hover()
    label = page.locator(f'.app-room-label.is-hovered[data-agent="{sid}"]')
    assert label.is_visible() and label.locator(".app-label-name").inner_text() == name
    assert label.locator(".app-label-project").inner_text() == project
    assert label.locator(".app-label-state").inner_text() == state
    assert "is-hovered" in row.get_attribute("class") and selected(page) == chosen
    page.locator("#app-search").hover()
    assert visible_ids() == expected

    chip = page.locator("#app-room-legend button").filter(has=page.get_by_text(project, exact=True)).first
    key = chip.get_attribute("data-project")
    assert chip.locator(".app-project-initial").inner_text() == folder.locator(".app-project-initial").inner_text()
    total_folders = page.locator("#app-projects .app-folder-tab").count()
    chip.click()
    assert page.locator("#app-projects .app-folder-name").all_inner_texts() == [project]
    assert page.locator('#app-project-filters [aria-pressed="true"]').inner_text() == project
    highlighted = page.locator(".app-island-sign .is-filtered")
    assert highlighted.first.is_visible() and highlighted.first.get_attribute("data-project") == key
    chip.click()
    assert chip.get_attribute("aria-pressed") == "false" and highlighted.count() == 0
    assert page.locator("#app-projects .app-folder-tab").count() == total_folders
    away = page.locator("#app-room-legend button").filter(has=page.get_by_text("議事録アプリ", exact=True))
    away.click()
    assert page.locator("#app-projects .app-folder-name").all_inner_texts() == ["議事録アプリ"]
    assert highlighted.count() == 0, "空席のプロジェクトを絞ると待機列に看板が出た"
    away.click()

    page.locator("#btn-settings").click()
    settings = page.locator('#modal [data-setting="labels"]')
    settings.get_by_role("button", name="出さない", exact=True).click()
    assert page.evaluate("localStorage.getItem('aioffice.app.labels')") == "off"
    assert visible_ids() == {sid for sid, _ in waiting}
    assert sorted(labels.all_text_contents()) == sorted(n for _, n in waiting)
    settings.get_by_role("button", name="自動", exact=True).click()
    page.keyboard.press("Escape")
    page.locator("#app-search").hover()
    assert visible_ids() == expected
    print("  ✓ R141-C 既定の名札・一覧と共通の番号・行から部屋へのホバー・凡例の絞り込みと解除・番号だけの設定")


def check_floor(browser, url, errors):
    """合成名簿で、部屋の表示・番の操作・表示中の更新と席札の三段を照合する。"""
    from floor_shots import make_world
    rows = [
        dict(session="floor-read", vendor="antigravity", state="working", verb="読込中", target="見出しを照合中"),
        dict(session="floor-ask", vendor="grok", state="waiting", attention=True, question="次の章に進みますか？",
             questionOptions=[{"label": "進む"}]),
        dict(session="floor-ask-two", vendor="claude", state="waiting", attention=True, question="資料を開きますか？"),
        dict(session="floor-stop", vendor="antigravity", state="waiting", err={"k": "api", "ago": 62}),
    ]
    for i, row in enumerate(rows):
        row.update(projectId=row["session"], name=f"資料 {i}", title=f"担当 {i}", age=62)
        if row.get("attention"):
            options = ["進む", "あとで"]
            row.update(ask={"askId": f"{i:032x}", "tool": "AskUserQuestion", "kind": "question",
                            "title": row["question"], "options": options, "qn": 1, "multi": 0},
                       questionOptions=[{"label": label} for label in options])
    world = dict(lang="ja", generatedAt=1000, roster=rows, employees=rows, setup={"hookInstalled": True})
    context = browser.new_context(viewport=VIEWPORT)
    try:
        page = context.new_page()
        sent = []
        page.on("request", lambda r: sent.append(r.url) if r.method == "POST" and
                re.search(r"/api/(?:instruct|approval/reply|answer)", r.url) else None)
        configure(page, world, errors, [])
        page.goto(url + "&t=3.2")
        page.wait_for_function("window.__office?.ready")
        legend = page.locator(".app-room-key .robot-legend")
        # 凡例は、主の部屋がドット絵のときだけ（3D の部屋のロボはまだ AI の種類の色ではない＝既定の 3D では出さない）
        assert legend.is_hidden(), "3D の部屋で凡例が出た（小窓のドット絵のための凡例が、主の部屋の説明に読める）"
        page.locator("#app-room-pixel").click()
        page.wait_for_function("() => !document.querySelector('.app-room-key .robot-legend').hidden", timeout=10000)
        assert legend.is_visible()
        assert legend.locator(".robot-key").all_text_contents() == ["Claude", "Gemini", "Grok"]
        page.locator("#btn-settings").click()
        setting = page.locator('#modal [data-setting="robotColor"]')
        setting.get_by_role("button", name="プロジェクト", exact=True).click()
        assert legend.is_hidden()
        setting.get_by_role("button", name="AI の種類", exact=True).click()
        page.keyboard.press("Escape")
        assert legend.is_visible()

        page.locator("#app-room-pixel").click()
        page.locator("#app-sidebar [data-app-session='floor-ask-two']").click()
        before = selected(page)
        assert before == "floor-ask-two" and page.locator("#app-answer kbd").count() >= 2
        page.evaluate("window.__office.debug.step(5)")
        lines = page.locator("#app-sidebar [data-app-session]").evaluate_all(
            "rows => Object.fromEntries(rows.map(r => [r.dataset.appSession, r.querySelector('.app-row-line').textContent]))")
        working = page.locator("#app-sidebar .app-session-row.is-working").count()
        waiting = page.locator("#app-your-count").inner_text()
        drawn = page.evaluate("window.__office.stats().actors")
        opener = page.locator("#app-floor-open")
        opener.click()
        floor = page.locator("#app-floor[open]")
        assert floor.is_visible()
        cards = floor.locator(".floor-seat")
        def check_card_spacing():
            rects = cards.evaluate_all("cards => cards.map(c => c.getBoundingClientRect().toJSON())")
            for i, a in enumerate(rects):
                for b in rects[i+1:]:
                    assert (a["right"] <= b["left"] or b["right"] <= a["left"]
                            or a["bottom"] <= b["top"] or b["bottom"] <= a["top"])

        assert cards.count() == drawn == len(rows)
        assert floor.locator(".floor-counts").inner_text() == f"作業中 {working}・あなたの番 {waiting}・止まった 1"
        for card in cards.all():
            assert card.locator(".floor-task").text_content() == lines[card.get_attribute("data-floor-session")]
        computed_design(page)
        for key in ["Tab"] * (len(rows) + 3) + ["Shift+Tab"] * (len(rows) + 3):
            page.keyboard.press(key)
            assert floor.evaluate("d => d.contains(document.activeElement)")
        for key in ("j", "k", "1", "2", "n", "w"):
            page.keyboard.press(key)
            assert selected(page) == before and not sent, f"仕事の様子から背後にキー {key} が届いた"
        page.keyboard.press("Escape")
        assert floor.count() == 0 and active_of(page) == "app-floor-open"

        opener.click()
        updated = deepcopy(world)
        for row in updated["roster"]:
            if row["session"] == "floor-read":
                row.update(vendor="codex", target="目次と突き合わせ中")
        page.evaluate("w => window.__office.inject(w)", updated)
        assert "ChatGPT" in floor.locator('[data-floor-session="floor-read"] .floor-model').inner_text()
        assert floor.locator('[data-floor-session="floor-read"] .floor-task').text_content() == page.locator(
            '#app-sidebar [data-app-session="floor-read"] .app-row-line').text_content()
        page.set_viewport_size({"width": 390, "height": 360})
        page.wait_for_function("""document.querySelectorAll('#app-floor [data-tier="compact"]').length === 4""")
        check_card_spacing()
        floor.locator('[data-floor-session="floor-ask"]').click()
        assert floor.count() == 0 and selected(page) == "floor-ask" and not sent

        page.set_viewport_size({"width": 1440, "height": 900})
        page.evaluate("w => window.__office.inject(w)", make_world(18))
        opener.click()
        page.wait_for_function("""document.querySelectorAll('#app-floor [data-tier="medium"]').length >= 17""")
        assert cards.count() == 18
        check_card_spacing()
        assert floor.locator('[data-tier="wide"]').count() == 0
        lines = page.locator("#app-sidebar [data-app-session]").evaluate_all(
            "rows => Object.fromEntries(rows.map(r => [r.dataset.appSession, r.querySelector('.app-row-line').textContent]))")
        for card in floor.locator('[data-tier="medium"]').all():
            task = card.locator(".floor-task")
            assert task.is_visible() and task.inner_text() == lines[card.get_attribute("data-floor-session")] != ""
            assert card.locator(".floor-task-row .robot-swatch").is_visible()
            assert card.locator(".floor-model").is_hidden() and card.locator(".floor-seat-foot").is_hidden()
            assert task.evaluate("""n => getComputedStyle(n).whiteSpace === 'nowrap' &&
                n.clientWidth > 0 && n.clientHeight <= Math.ceil(parseFloat(getComputedStyle(n).lineHeight))""")
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.evaluate("w => window.__office.inject(w)", make_world(12))
        page.wait_for_function("""document.querySelectorAll('#app-floor [data-tier="wide"]').length === 12""")
        assert cards.count() == 12 and floor.locator(".floor-seat-foot:visible").count() == 12
        check_card_spacing()
        print("  ✓ R145 凡例・一覧との一致・キーとフォーカス・名簿更新・18人の仕事の一行・12人の広い札")
    finally:
        context.close()


def check_today_card(page):
    """R129 今日の 1 枚: 左の足元のボタン → 本物の daemon の /api/digest（この一時 home＝記録なし）と部屋のドット絵の写し →
    窓に 1200×675 の PNG・保存名は日付だけ・保存のリンクに手が置かれる → Esc で閉じてボタンへ戻る・object URL を返す。
    名前が入らないことは構造で守る（ui/core/today.js は名前の鍵を返さない＝today.test.js・部屋の canvas は文字を描かない）。"""
    page.evaluate("""() => { window.__revoked = []; const r = URL.revokeObjectURL.bind(URL);
      URL.revokeObjectURL = (u) => { window.__revoked.push(u); r(u); }; }""")
    button = page.locator("#app-today")
    assert button.is_visible() and button.inner_text() == "今日の 1 枚", f"左の足元に「今日の 1 枚」が無い: {button.inner_text()!r}"
    button.click()
    page.wait_for_selector("#app-today-card img", timeout=30000)
    page.wait_for_function("() => document.querySelector('#app-today-card img').complete", timeout=10000)
    got = page.evaluate("""() => { const img = document.querySelector('#app-today-card img'), a = document.querySelector('#app-today-card a');
        return { w: img.naturalWidth, h: img.naturalHeight, src: img.src, name: a.download, href: a.href === img.src,
                 focus: document.activeElement === a, role: document.querySelector('#app-today-card').getAttribute('role') }; }""")
    assert (got["w"], got["h"]) == (1200, 675) and got["src"].startswith("blob:"), f"今日の 1 枚の絵が 1200×675 の PNG でない: {got}"
    assert re.fullmatch(r"ai-office-\d{4}-\d{2}-\d{2}\.png", got["name"]) and got["href"] and got["focus"] and got["role"] == "dialog", \
        f"保存のリンク・名前・手の置き場が違う: {got}"
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('#app-today-card')", timeout=5000)
    after = page.evaluate("() => ({ focus: document.activeElement === document.querySelector('#app-today'), revoked: window.__revoked })")
    assert after["focus"] and got["src"] in after["revoked"], f"閉じた後にボタンへ戻らない・object URL を返していない: {after}"
    print("  ✓ R129 今日の 1 枚: 左の足元 → 1200×675 の PNG を窓で見せる・保存名は日付だけ・Esc で閉じてボタンへ戻る")


# ── R143-S2a: ボスの報告（左の 1 行・報告パネル・入口・AI なしの提案の回収）──────────────────────────────────────────
# A 自分の daemon（一時 HOME・合成のタイムラインの DB と会話ファイル＝名簿の窓の外で返事を待つ 2 人）の本物の GET /api/boss/brief・report を
#   画面へ流す: 行の数＝サーバーの数・未読の点・押すとパネル（旗 bossOpen・会話の列は inert）・提案の行は textContent（拾えない返事には出ない）・
#   Esc／［戻る］・キー b（入力欄・検索・端末・モーダル・変換中・押しっぱなしでは効かない）・#boss と #boss=notify・数える口の via・
#   /api/instruct と /api/boss/run の POST 0 件。
# B 固定の世界（tests/fixtures/world/boss.json＋tests/fixtures/boss/boss.json＝ui_shot.boss_fixture＝サーバーの関数で組む）: あなたの番の数が
#   サーバーの waiting と一致（並びは一覧のまま）・各組・提案・AI を入れた人だけの［ボスに読ませる］＝runBoss だけ・静か・読めない・en・未読・引けない。
# C 固定時刻・デモでは出ない（ボスの口も引かない）・?boss=1 の見本で部屋のボスのロボを押すとパネル（数える口へは送らない）。
BOSS_WORLD = ROOT / "tests" / "fixtures" / "world" / "boss.json"
BOSS_SIDS = {"props": "1a2b3c4d-0000-4000-8000-0000000000a1", "plain": "5e6f7a8b-0000-4000-8000-0000000000a2"}
BOSS_POISON = "<img src=x onerror=self.bossPwned=1>"
BOSS_SECRET = "BOSS_REPLY_BODY"
BOSS_HIDE = "() => document.querySelector('#app-boss-row').hidden"


def boss_quiet_events(page):
    """頁を何度も開き直す節は、知らせの口（/api/events の SSE）を空の 200 で返す＝本物の daemon の購読の上限（8）に、閉じた頁の購読が
    残ったまま当たらない（当たると 429 を console に出す）。画面は 3 秒ごとの取り直しに落ちるだけ。"""
    page.route("**/api/events*", lambda route: route.fulfill(status=200, content_type="text/event-stream", body=""))


def boss_home(root):
    """一時 HOME: タイムラインの DB（4 時間前に Stop した人が 2 人）と、人が動かした会話ファイル（名簿の窓の外＝更新は 4 時間前）。"""
    if str(ROOT / "server") not in sys.path:
        sys.path.insert(0, str(ROOT / "server"))
    import office_timeline as tl
    from contextlib import closing
    home = root / "home"
    (home / ".claude" / "office_events").mkdir(parents=True)
    (home / "data").mkdir()
    (home / "data" / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")
    now = time.time()
    rows, sessions = [], []
    for n, (key, sid) in enumerate(BOSS_SIDS.items()):
        for ago, ev in ((4 * 3600 + 300 + n, "UserPromptSubmit"), (4 * 3600 + n * 60, "Stop")):
            rows.append((now - ago, tl._day(now - ago), sid, "claude", ev, "", "", "", "", "", "", 1))
        sessions.append((sid, "claude", "c" + sid[-6:], "abcdefabcdef", ("週報の下書き", "ログの整理")[n], now - 5 * 3600, now - 4 * 3600))
    with closing(tl._connect(home / tl.DB_FILE)) as db, db:
        db.executemany("INSERT INTO events(ts,day,sid,vendor,ev,tool,tgt,kind,nt,sub,task,ok) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        db.executemany("INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?)", sessions)
    replies = {"props": f"{BOSS_SECRET}\n\n## 次の一手（推し順）\n1. **推し**: <b>門</b>を足す\n2. {BOSS_POISON}\n3. 文書を直す\n",
               "plain": f"{BOSS_SECRET} だけの返事です。"}
    projects = home / ".claude" / "projects" / "-smoke-boss"
    projects.mkdir(parents=True)
    old = now - 4 * 3600
    for key, sid in BOSS_SIDS.items():
        path = projects / f"{sid}.jsonl"
        lines = [{"type": "user", "origin": {"kind": "human"}, "promptSource": "typed", "entrypoint": "cli", "cwd": "/smoke/boss",
                  "timestamp": "2026-11-25T00:00:00Z", "message": {"role": "user", "content": "PRIVATE_PROMPT"}},
                 {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": replies[key]}]}}]
        path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
        os.utime(path, (old, old))
    return home


def boss_api(port, path):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"X-Office-Local": "1"})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read().decode("utf-8"))


def boss_state(page):
    return page.evaluate("""() => ({ flag: document.documentElement.dataset.bossOpen || null,
      open: !document.querySelector('#app-boss-panel').hidden,
      inert: ['.app-header', '#app-activity-scroll', '#app-terminal', '#app-compose'].map((s) => document.querySelector(s).inert),
      dbg: window.__office.debug.boss() })""")


def boss_watch(page):
    """画面が出した要求（method, 道筋, 本文）を控える。"""
    seen = []
    page.on("request", lambda r: seen.append((r.method, urlparse(r.url).path, r.post_data or "")))
    return seen


def boss_posts(seen, path):
    return [json.loads(body or "null") for method, p, body in seen if method == "POST" and p == path]


def check_boss_live(context, port, home, errors):
    """A: 本物の daemon の brief・report。"""
    page = context.new_page()
    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
    page.on("console", lambda msg: errors.append(f"console.error: {msg.text}") if msg.type == "error" else None)
    seen = boss_watch(page)
    page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
    page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
    page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
    row = page.locator("#app-boss-row")
    row.wait_for(state="visible", timeout=30000)
    brief = boss_api(port, "/api/boss/brief")
    c = brief["counts"]
    assert brief["ok"] and brief["finished"]["ok"] and (c["finished"], c["stopped"]) == (2, 0), f"前提: 本物の brief が違う: {c}"
    shown = row.locator(".app-boss-counts").inner_text()
    assert row.locator(".app-boss-label").inner_text() == "ボス" and shown == f"止まった {c['stopped']} · 終わった {c['finished']}", \
        f"左の行の数がサーバーの数と違う: {shown!r} / {c}"
    assert row.locator(".app-boss-dot").is_visible(), "まだ見ていない端末に未読の点が無い"
    print(f"  ✓ R143-S2a 左の 1 行＝「ボス {shown}」（本物の daemon の counts と一致・0 は 0）・未読の点")

    row.click()
    page.wait_for_function("() => document.querySelectorAll('#app-boss-panel .app-boss-props').length === 1", timeout=15000)
    st = boss_state(page)
    assert st["flag"] == "1" and st["open"] and all(st["inert"]) and st["dbg"]["lastVia"] == "row", f"押してもパネル／旗／inert が違う: {st}"
    heads = {key: sid[:8] for key, sid in BOSS_SIDS.items()}
    got = page.evaluate("""() => { const panel = document.querySelector('#app-boss-panel');
      const rows = [...panel.querySelectorAll('.app-boss-item.is-finished')];
      return { names: rows.map((r) => [r.dataset.bossHead, r.querySelector('.app-boss-name').textContent]),
        props: [...panel.querySelectorAll('.app-boss-props')].map((b) => [b.previousElementSibling.dataset.bossHead,
          [...b.querySelectorAll('.app-boss-prop')].map((p) => [p.firstChild.textContent, Boolean(p.querySelector('.app-boss-rec'))])]),
        imgs: panel.querySelectorAll('img, b').length, pwned: window.bossPwned === 1, text: panel.textContent }; }""")
    assert sorted(got["names"]) == sorted([[heads["props"], "週報の下書き"], [heads["plain"], "ログの整理"]]), f"終わった人の名前: {got['names']}"
    assert got["props"] == [[heads["props"], [["推し: <b>門</b>を足す", True], [BOSS_POISON, False], ["文書を直す", False]]]], \
        f"提案の行（textContent・拾えない返事には出ない）が違う: {got['props']}"
    assert got["imgs"] == 0 and not got["pwned"] and BOSS_SECRET not in got["text"], f"返事の文が HTML になった／本文が出た: {got}"
    assert not row.locator(".app-boss-dot").is_visible(), "開いた後も未読の点が残った"
    seen_at = page.evaluate("() => Number(localStorage.getItem('aioffice.app.bossSeen'))")
    assert seen_at == brief["at"], f"見た時刻（端末ごと）がまとめの時刻でない: {seen_at} / {brief['at']}"
    print("  ✓ R143-S2a 行を押すとパネル（旗 bossOpen＝\"1\"・会話の列は inert）・窓の外の 2 人・提案の行は textContent（拾えない返事には出ない）・見た時刻は端末へ")

    page.keyboard.press("Escape")
    st = boss_state(page)
    assert st["flag"] is None and not st["open"] and not any(st["inert"]), f"Esc で閉じない／旗が残る: {st}"
    assert page.evaluate("() => document.activeElement?.id") == "app-boss-row", "閉じた後に行へ戻らない"
    page.evaluate("() => document.activeElement?.blur()")
    page.keyboard.press("b")
    assert boss_state(page)["open"] and boss_state(page)["dbg"]["lastVia"] == "key", "キー b で開かない"
    page.locator(".app-boss-back").click()
    assert not boss_state(page)["open"], "［戻る］で閉じない"
    page.evaluate("() => document.activeElement?.blur()")
    page.keyboard.press("b")
    page.keyboard.press("b")
    assert not boss_state(page)["open"], "キー b でもう一度押しても閉じない"
    for _ in range(3):
        page.keyboard.down("b")                                            # 押しっぱなし＝最初の 1 回だけ
    page.keyboard.up("b")
    assert boss_state(page)["open"], "押しっぱなしの b で開いて閉じた（repeat を受けた）"
    page.keyboard.press("Escape")
    opens = boss_state(page)["dbg"]["opens"]
    # この一時 HOME の名簿は空（窓の外の 2 人だけ）＝選んだ会話が無く入力欄は止まっている。打てる形にして確かめる
    page.evaluate("() => { const i = document.querySelector('#app-input'); i.disabled = false; i.focus(); }")
    page.keyboard.type("b")
    page.locator("#app-search").click()
    page.keyboard.type("b")
    assert page.locator("#app-input").input_value() == "b" and page.locator("#app-search").input_value() == "b", "入力欄・検索に b が入らない"
    page.evaluate("() => { const i = document.querySelector('#app-input'); i.value = ''; i.disabled = true; }")
    page.locator("#app-search").fill("")
    page.evaluate("""() => { const x = document.createElement('div'); x.className = 'xterm'; x.id = 'boss-xterm';
        const d = document.createElement('div'); d.tabIndex = 0; x.append(d); document.querySelector('#app-terminal').after(x); d.focus(); }""")
    page.keyboard.press("b")
    page.evaluate("() => document.querySelector('#boss-xterm').remove()")
    page.locator("#btn-settings").click()
    page.wait_for_function("() => !document.querySelector('#modalwrap').hidden", timeout=5000)
    page.keyboard.press("b")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=5000)
    page.evaluate("""() => { document.activeElement?.blur();
      for (const init of [{ key: 'b', isComposing: true }, { key: 'b', keyCode: 229 }]) {
        const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
        if (init.keyCode) Object.defineProperty(e, 'keyCode', { get: () => init.keyCode });
        document.body.dispatchEvent(e); } }""")
    st = boss_state(page)
    assert not st["open"] and st["dbg"]["opens"] == opens, f"入力欄・検索・端末・モーダル・変換中で b が効いた: {st}"
    print("  ✓ R143-S2a Esc・［戻る］で閉じて行へ戻る・キー b で開閉（押しっぱなしは 1 回）・入力欄／検索／端末／モーダル／変換中では効かない")

    page.evaluate("() => { location.hash = '#boss'; }")
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    hashed = page.evaluate("() => ({ via: window.__office.debug.boss().lastVia, hash: location.hash })")
    assert hashed == {"via": "hash", "hash": ""}, f"#boss で開かない・URL の #boss が残る: {hashed}"
    page.keyboard.press("Escape")
    page.evaluate("() => { location.hash = '#boss=notify'; }")
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    assert boss_state(page)["dbg"]["lastVia"] == "notify", "通知から開くリンク（#boss=notify）で開かない"
    page.keyboard.press("Escape")
    time.sleep(0.5)
    vias = [body.get("via") for body in boss_posts(seen, "/api/boss/event")]
    assert vias == ["row", "key", "key", "key", "hash", "notify"] and all(b.get("ev") == "open" for b in boss_posts(seen, "/api/boss/event")), \
        f"数える口へ送った入口が違う（開いた回だけ・閉じた回は送らない）: {vias}"
    stats = [json.loads(line) for line in (home / ".claude" / "office_boss" / "stats.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [s["via"] for s in stats if s.get("ev") == "open"] == vias, f"サーバーの stats.jsonl に入口が残らない: {stats}"
    assert not boss_posts(seen, "/api/instruct") and not boss_posts(seen, "/api/boss/run"), "ボスの画面が指示や AI の口を叩いた"
    assert not [p for m, p, _b in seen if m == "POST" and p not in ("/api/boss/event", "/api/funnel")], \
        f"ボスの操作が数える口のほかへ POST した: {[(m, p) for m, p, _b in seen if m == 'POST']}"
    print(f"  ✓ R143-S2a #boss・#boss=notify で開く（URL の印は消す）・数える口へ届いた入口 {vias}（stats.jsonl と一致）・/api/instruct と /api/boss/run の POST 0 件")

    # パネルの上で「新しい会話」のメニューを開いた＝Esc はメニューの側へ（次の Esc でパネル）
    row.click()
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    page.locator("#app-new").click()
    page.wait_for_function("() => !document.querySelector('#app-new-menu').hidden", timeout=5000)
    page.keyboard.press("Escape")
    menu = page.evaluate("() => ({ menu: !document.querySelector('#app-new-menu').hidden, open: window.__office.debug.boss().open })")
    assert menu == {"menu": False, "open": True}, f"パネルの上のメニューを Esc で閉じない／パネルまで閉じた: {menu}"
    page.keyboard.press("Escape")
    assert not boss_state(page)["open"], "メニューを閉じた次の Esc でパネルが閉じない"
    print("  ✓ R143-S2a パネルの上で開いた「新しい会話」のメニューは Esc で先に閉じる（次の Esc でパネル）")
    page.close()


def check_boss_fixture(context, port, errors):
    """B: 固定の世界とサーバーの関数で組んだ brief・report（ui_shot.boss_fixture）を live の画面へ流す。"""
    from ui_shot import boss_fixture
    world = json.loads(BOSS_WORLD.read_text(encoding="utf-8"))
    fx = boss_fixture("boss", world)
    current = {"world": world, "brief": fx["brief"], "report": fx["report"]}
    page = context.new_page()
    configure(page, world, errors, [])
    boss_quiet_events(page)
    page.unroute("**/api/office*")
    page.route("**/api/office*", lambda route: route.fulfill(status=200, content_type="application/json",
                                                             body=json.dumps(current["world"], ensure_ascii=False)))
    events = []

    def boss_route(route):
        name = urlparse(route.request.url).path.rsplit("/", 1)[-1]
        if name == "event":
            events.append(json.loads(route.request.post_data or "null"))
            return route.fulfill(status=200, content_type="application/json", body='{"ok": true}')
        # R143-S2b: 下書きの口（drafts）も固定の答え（ui_shot.boss_fixture＝サーバーの関数で組んだ枠）
        return route.fulfill(status=200, content_type="application/json",
                             body=json.dumps(current.get(name, fx.get(name, {"ok": False})), ensure_ascii=False))

    page.route("**/api/boss/*", boss_route)
    seen = boss_watch(page)
    # 引けない口の見本: 頁の fetch が /api/boss/ を通信の失敗にする（本物の 404 はブラウザが console に「Failed to load resource」を出す）。
    # smoke.bossHang＝報告の答えが届かない（開き直した直後の、答えが届くまでの画面を見る）
    page.add_init_script("""try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}
      (() => { const real = window.fetch.bind(window);
        window.fetch = (input, init) => { const url = typeof input === 'string' ? input : (input && input.url) || '';
          if (url.includes('/api/boss/') && localStorage.getItem('smoke.bossOffline') === '1') return Promise.reject(new TypeError('offline'));
          if (url.includes('/api/boss/report') && localStorage.getItem('smoke.bossHang') === '1') return new Promise(() => {});
          return real(input, init); }; })();""")

    def load():
        page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
        page.wait_for_function("window.__office && window.__office.ready", timeout=30000)

    load()
    row = page.locator("#app-boss-row")
    row.wait_for(state="visible", timeout=15000)
    c = fx["brief"]["counts"]
    assert row.locator(".app-boss-counts").inner_text() == f"止まった {c['stopped']} · 終わった {c['finished']}" == "止まった 2 · 終わった 5"
    turn_names = page.locator("#app-attention-list .app-session-row .app-row-name").all_inner_texts()
    assert int(page.locator("#app-your-count").inner_text()) == len(turn_names) == c["waiting"] == 2, \
        f"あなたの番の数（画面の listGroups）とサーバーの waiting が違う: {turn_names} / {c['waiting']}"
    row.click()
    page.wait_for_function("() => document.querySelectorAll('#app-boss-panel .app-boss-props').length === 3", timeout=15000)
    got = page.evaluate("""() => { const p = document.querySelector('#app-boss-panel');
      const sec = (k) => p.querySelector(`[data-boss-section="${k}"]`);
      return { turn: [...sec('turn').querySelectorAll('.app-boss-name')].map((n) => n.textContent),
        turnN: sec('turn').querySelector('.app-boss-n').textContent, stopN: sec('stopped').querySelector('.app-boss-n').textContent,
        stop: [...sec('stopped').querySelectorAll('.app-boss-name')].map((n) => n.textContent),
        classes: [...sec('finished').querySelectorAll('.app-boss-class')].map((g) => [g.dataset.bossClass, g.querySelectorAll('.app-boss-item').length]),
        props: [...p.querySelectorAll('.app-boss-props')].map((b) => [b.previousElementSibling.dataset.bossHead,
          [...b.querySelectorAll('.app-boss-prop')].map((x) => [x.firstChild.textContent, Boolean(x.querySelector('.app-boss-rec'))])]),
        run: Boolean(p.querySelector('.app-boss-run')), prose: [...p.querySelectorAll('.app-boss-prose p')].map((n) => n.textContent) }; }""")
    want_props = [[head, [[i["text"], i["rec"]] for i in items]] for head, items in fx["report"]["proposals"].items()]
    assert got["turn"] == turn_names and got["turnN"] == str(c["waiting"]), f"パネルのあなたの番が一覧と違う（並べ直した）: {got['turn']} / {turn_names}"
    assert got["stopN"] == "2" and sorted(got["stop"]) == sorted(s["name"] for s in fx["brief"]["stopped"]), f"止まった: {got}"
    assert got["classes"] == [["failed", 1], ["noProof", 2], ["proof", 2]], f"終わったの並び（失敗 → 証拠なし → 証拠あり）: {got['classes']}"
    assert sorted(got["props"]) == sorted(want_props) and len(want_props) == 3, f"提案の行がサーバーの関数の答えと違う: {got['props']} / {want_props}"
    assert got["prose"] == fx["brief"]["prose"] and not got["run"], f"文・［ボスに読ませる］（AI の無い人には出さない）: {got}"
    # 開いている間は R142 の J／K・数字が何も起こさない（旗 bossOpen）＝選んでいる人も答えも動かない
    before = selected(page)
    page.evaluate("() => document.activeElement?.blur()")
    for key in ("j", "k", "1", "2"):
        page.keyboard.press(key)
    time.sleep(0.4)
    assert selected(page) == before and boss_state(page)["open"], f"報告パネルの間に J／K・数字が効いた: {selected(page)} / {before}"
    assert not [p for m, p, _b in seen if m == "POST" and p.startswith(("/api/approval", "/api/instruct"))], "報告パネルの間に答えが出た"
    # パネルのあなたの番の行を押す＝閉じてその人の会話へ（本人の選択）
    target = page.locator('#app-boss-panel [data-boss-section="turn"] .app-boss-item').first
    want = target.get_attribute("data-boss-key").split(":", 1)[1]
    target.click()
    st = boss_state(page)
    assert not st["open"] and st["flag"] is None and selected(page) == want, f"パネルの行を押しても閉じてその人へ行かない: {st} {selected(page)}"
    print("  ✓ R143-S2a 固定の世界: あなたの番の数＝サーバーの waiting（並びは一覧のまま）・止まった 2・終わった 失敗→証拠なし→証拠あり・"
          "提案の行＝サーバーの関数・文 3 つ・開いている間は J／K・数字が効かない・行を押すと閉じてその人の会話へ")

    # 開き直したとき＝前の回の提案を捨てる（その回の答えが届くまでは最新のまとめだけ）・取り直しの失敗も前の提案を捨てる
    counts_js = """() => ({ props: document.querySelectorAll('#app-boss-panel .app-boss-props').length,
      finished: document.querySelectorAll('#app-boss-panel .app-boss-item.is-finished').length })"""
    page.evaluate("() => localStorage.setItem('smoke.bossHang', '1')")
    row.click()
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    hung = page.evaluate(counts_js)
    page.evaluate("() => localStorage.removeItem('smoke.bossHang')")
    page.keyboard.press("Escape")
    assert hung == {"props": 0, "finished": 5}, f"開き直したのに、答えが届く前に前の回の提案が出た: {hung}"
    row.click()
    page.wait_for_function("() => document.querySelectorAll('#app-boss-panel .app-boss-props').length === 3", timeout=15000)
    page.evaluate("() => localStorage.setItem('smoke.bossOffline', '1')")
    page.evaluate("() => window.__office.debug.bossReload()")
    try:
        page.wait_for_function("() => document.querySelectorAll('#app-boss-panel .app-boss-props').length === 0", timeout=10000)
    finally:
        page.evaluate("() => localStorage.removeItem('smoke.bossOffline')")
    assert page.evaluate(counts_js) == {"props": 0, "finished": 5}, "取り直しに失敗したのに、前の提案が残った／まとめが消えた"
    page.keyboard.press("Escape")
    print("  ✓ R143-S2a 開き直した直後（答えが届く前）と取り直しの失敗は、前の回の提案を捨てて最新のまとめだけを出す")

    # AI を入れた人だけの［ボスに読ませる］: 入口（行・キー・#boss・通知のリンク）は開くだけ＝runBoss は 0 回・押したときだけ 1 回（S2a は送らない）
    ai = dict(fx["report"], ai={"enabled": True, "available": True, "reason": "", "running": False, "last": None})
    current.update(brief=ai, report=ai)
    load()
    row.wait_for(state="visible", timeout=15000)
    for how in ("row", "key", "hash", "notify"):
        if how == "row":
            row.click()
        elif how == "key":
            page.keyboard.press("b")
        else:
            page.evaluate("(h) => { location.hash = h; }", "#boss" if how == "hash" else "#boss=notify")
        page.wait_for_function("() => window.__office.debug.boss().open && document.querySelector('#app-boss-panel .app-boss-run')", timeout=10000)
        assert page.evaluate("() => window.__office.debug.boss().runs") == 0, f"{how} で開いただけで runBoss が走った"
        page.keyboard.press("Escape")
    row.click()
    page.locator("#app-boss-panel .app-boss-run").click()
    dbg = page.evaluate("() => window.__office.debug.boss()")
    assert dbg["runs"] == 1 and page.locator(".app-boss-ai-note").inner_text() == "ボスの読み（AI）はまだ入っていません", f"［ボスに読ませる］: {dbg}"
    assert not [p for m, p, _b in seen if p == "/api/boss/run"], "S2a で AI の口を叩いた"
    assert [e["via"] for e in events][-5:] == ["row", "key", "hash", "notify", "row"], f"数える口の via: {events}"
    page.keyboard.press("Escape")
    print("  ✓ R143-S2a AI を入れた人だけの［ボスに読ませる］: 行・キー b・#boss・通知のリンクは開くだけ（runBoss 0 回）・押したときだけ runBoss（S2a は送らない）")

    # 0 の表示・静か・読めない「終わった」・en・未読（端末ごとの見た時刻）・引けないときは出さない
    base = fx["brief"]
    quiet = dict(base, counts=dict(base["counts"], stopped=0, finished=0, failed=0, noProof=0, proof=0),
                 stopped=[], finished=dict(base["finished"], failed=[], noProof=[], proof=[]))
    unread_fin = dict(base, counts=dict(base["counts"], finished=None, failed=None, noProof=None, proof=None),
                      finished={"ok": False, "why": "no-hook", "failed": [], "noProof": [], "proof": [], "more": 0})
    for label, value, want in (("静か", quiet, "いまは静かです"), ("読めない", unread_fin, "止まった 2 · 終わった —")):
        current.update(brief=value, report=value)
        load()
        row.wait_for(state="visible", timeout=15000)
        text = row.locator(".app-boss-counts").inner_text()
        assert text == want, f"{label}の行: {text!r}"
    # 名簿が読めない（counts.stopped が null）＝行もパネルも「—」・「止まった人はいません」と言い切らない
    unknown_stop = dict(base, counts=dict(base["counts"], stopped=None), stopped=[])
    current.update(brief=unknown_stop, report=unknown_stop)
    load()
    row.wait_for(state="visible", timeout=15000)
    assert row.locator(".app-boss-counts").inner_text() == "止まった — · 終わった 5"
    row.click()
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    stop = page.evaluate("""() => { const s = document.querySelector('#app-boss-panel [data-boss-section="stopped"]');
      return { n: s.querySelector('.app-boss-n').textContent, none: s.querySelectorAll('.app-boss-none').length }; }""")
    page.keyboard.press("Escape")
    assert stop == {"n": "—", "none": 0}, f"読めない止まった人を 0 人と言った: {stop}"
    en_world = dict(world, lang="en")
    current.update(world=en_world, brief=dict(base, lang="en"), report=dict(fx["report"], lang="en"))
    load()
    row.wait_for(state="visible", timeout=15000)
    assert (row.locator(".app-boss-label").inner_text(), row.locator(".app-boss-counts").inner_text()) == ("Boss", "stopped 2 · finished 5")
    current.update(world=world, brief=base, report=fx["report"])
    load()
    row.wait_for(state="visible", timeout=15000)
    page.evaluate(f"() => localStorage.setItem('aioffice.app.bossSeen', '{base['at']}')")
    load()
    row.wait_for(state="visible", timeout=15000)
    assert not row.locator(".app-boss-dot").is_visible(), "見た後のまとめで未読の点が出た"
    newer = json.loads(json.dumps(base))
    newer["at"] = base["at"] + 600
    newer["finished"]["proof"][0]["finishedAt"] = base["at"] + 300
    current.update(brief=newer, report=newer)
    load()
    row.wait_for(state="visible", timeout=15000)
    assert row.locator(".app-boss-dot").is_visible(), "見た時刻より新しい「終わった」があるのに未読の点が無い"
    # 同じ端末の別のタブで報告を開いた（storage の知らせ）＝未読の点が消える・保存の時刻は後ろへ戻さない
    page.evaluate("""(at) => { localStorage.setItem('aioffice.app.bossSeen', String(at));
      window.dispatchEvent(new StorageEvent('storage', { key: 'aioffice.app.bossSeen', newValue: String(at) })); }""", newer["at"])
    assert not row.locator(".app-boss-dot").is_visible(), "別のタブで見た時刻が進んでも未読の点が消えない"
    page.evaluate("(at) => localStorage.setItem('aioffice.app.bossSeen', String(at))", newer["at"] + 1000)
    row.click()
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    page.keyboard.press("Escape")
    kept = page.evaluate("() => Number(localStorage.getItem('aioffice.app.bossSeen'))")
    assert kept == newer["at"] + 1000, f"別のタブが書いた新しい見た時刻を、古いまとめの時刻で巻き戻した: {kept}"
    for label, value in (("まだ作っている", {"v": 1, "ok": False, "why": "warming"}),
                         ("止めてある", {"v": 1, "ok": False, "disabled": True, "why": "env-off"})):
        current.update(brief=value, report=value)
        load()
        page.wait_for_timeout(1200)
        assert page.evaluate(BOSS_HIDE), f"ボスのまとめが{label}のに行が出た"
    current.update(brief=base, report=fx["report"])
    page.evaluate("() => localStorage.setItem('smoke.bossOffline', '1')")
    load()
    page.wait_for_timeout(1500)
    assert page.evaluate(BOSS_HIDE), "ボスの口が引けないのに行が出た"
    page.evaluate("() => localStorage.removeItem('smoke.bossOffline')")
    page.close()
    print("  ✓ R143-S2a 全部 0＝「いまは静かです」・読めない＝「終わった —」・読めない止まった人は「—」（0 人と言わない）・en・"
          "未読の点（端末の見た時刻より新しいときだけ・別のタブの見た時刻を読み直す・後ろへ戻さない）・引けないときは行を出さない")


def check_boss_fixed(context, port, errors):
    """C: 固定時刻・デモは出さない（ボスの口も引かない）・?boss=1 の見本で部屋のボスのロボを押す（数える口へは送らない）。"""
    from ui_shot import boss_fixture
    world = json.loads(BOSS_WORLD.read_text(encoding="utf-8"))
    fx = boss_fixture("boss", world)
    for suffix, label in (("&t=3.2", "固定時刻"), ("&demo=1", "デモ")):
        page = context.new_page()
        page.emulate_media(reduced_motion="reduce")
        configure(page, world, errors, [])
        boss_quiet_events(page)
        seen = boss_watch(page)
        page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11{suffix}")
        page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
        page.wait_for_timeout(1000)
        assert page.evaluate(BOSS_HIDE), f"{label}でボスの行が出た"
        assert not [p for _m, p, _b in seen if p.startswith("/api/boss/")], f"{label}でボスの口を引いた"
        page.close()
    page = context.new_page()
    configure(page, world, errors, [])
    boss_quiet_events(page)
    seen = boss_watch(page)
    page.route("**/api/boss/*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(
        fx.get(urlparse(route.request.url).path.rsplit("/", 1)[-1], {"ok": False}), ensure_ascii=False)))
    page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11&t=3.2&boss=1")
    page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
    page.locator("#app-boss-row").wait_for(state="visible", timeout=15000)
    page.locator(".app-room-pip-hide").click()
    point = page.evaluate("""() => { const p = window.__office.debug.bossPoint(), r = document.querySelector('#app-room').getBoundingClientRect();
      return p && { x: r.left + p.left, y: r.top + p.top, inside: p.left > 0 && p.top > 0 && p.left < r.width && p.top < r.height }; }""")
    assert point and point["inside"], f"部屋のボスのロボが窓の中に居ない: {point}"
    page.mouse.move(point["x"], point["y"])
    assert page.evaluate("() => document.querySelector('#app-room').style.cursor") == "pointer", "ボスのロボの上で指の形にならない"
    page.mouse.click(point["x"], point["y"])
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=15000)
    dbg = page.evaluate("() => window.__office.debug.boss()")
    assert dbg["lastVia"] == "robot" and page.evaluate("() => document.documentElement.dataset.bossOpen") == "1", f"ロボを押して開かない: {dbg}"
    assert not boss_posts(seen, "/api/boss/event"), "固定時刻の見本が数える口へ送った"
    # 開いたまま［大きく］を押した後にロボを押す＝中央の列（報告パネル）を見える形へ戻して［戻る］へ
    page.locator("#app-room-expand").click()
    page.wait_for_function("() => window.__office.debug.roomWide() === true", timeout=5000)
    page.wait_for_timeout(500)
    wide = page.evaluate("""() => { const p = window.__office.debug.bossPoint(), r = document.querySelector('#app-room').getBoundingClientRect();
      return p && { x: r.left + p.left, y: r.top + p.top, inside: p.left > 0 && p.top > 0 && p.left < r.width && p.top < r.height }; }""")
    assert wide and wide["inside"], f"大きく開いた部屋にボスのロボが居ない: {wide}"
    page.mouse.click(wide["x"], wide["y"])
    page.wait_for_function("() => window.__office.debug.roomWide() === false", timeout=10000)
    back = page.evaluate("""() => ({ open: window.__office.debug.boss().open, panel: !document.querySelector('#app-boss-panel').hidden,
      focus: Boolean(document.activeElement?.classList.contains('app-boss-back')) })""")
    assert back == {"open": True, "panel": True, "focus": True}, f"大きく開いた後のロボで報告パネルが前に戻らない: {back}"
    # 開いている間に部屋で人を押す（本人の選択）＝パネルを閉じてその人の会話へ（一覧・パネルの行と同じ）
    target = page.evaluate("""() => {
      const r = document.querySelector('#app-room').getBoundingClientRect(), b = window.__office.debug.bossPoint();
      const show = document.querySelector('.app-room-pip-show')?.getBoundingClientRect(), sel = window.__office.debug.selected();
      const pts = (window.__office.debug.world()?.agents || []).map((a) => [a.session || a.id, window.__office.debug.agentPoint(a.session || a.id)])
        .filter(([, p]) => p && Number.isFinite(p.left) && Number.isFinite(p.top));
      for (const [id, p] of pts) {
        const x = r.left + p.left, y = r.top + p.top;
        if (id === sel || !b || Math.hypot(p.left - b.left, p.top - b.top) < 90) continue;
        if (p.left < 12 || p.top < 12 || p.left > r.width - 12 || p.top > r.height - 12) continue;
        if (show && x >= show.left - 4 && x <= show.right + 4 && y >= show.top - 4 && y <= show.bottom + 4) continue;
        if (pts.some(([other, q]) => other !== id && Math.hypot(q.left - p.left, q.top - p.top) < 40)) continue;
        return { id, x, y };
      }
      return null; }""")
    assert target, "部屋で押せる別の人が居ない"
    page.mouse.click(target["x"], target["y"])
    page.wait_for_function("() => !window.__office.debug.boss().open", timeout=15000)
    got = page.evaluate("() => ({ flag: document.documentElement.dataset.bossOpen || null, sel: window.__office.debug.selected() })")
    assert got == {"flag": None, "sel": target["id"]}, f"部屋で人を押してもパネルが閉じない／その人へ移らない: {got}"
    page.close()
    print("  ✓ R143-S2a 固定時刻・デモでは行を出さずボスの口も引かない・?boss=1 の見本で部屋のボスのロボ（52px）を押すとパネル（via robot・数える口へは送らない）・"
          "開いたまま［大きく］の後のロボで前へ戻る・開いている間に部屋で人を押すと閉じてその人へ")


# ── R143-S2b: ボスの下書き（AI なし・「あなたの番」の下の別枠・入れる／コピー／見送る・数える配線）────────────────────────────
# 本人の裁定（2026-11-26「入れるを絞る」）: ［入れる］は名簿の中の会話だけ（その会話を選んで中央の入力欄に置くだけ・送るのは人の Enter）・
# 名簿の外の会話の下書きは［コピー］［見送る］だけ・枠のキーは持たない（ふつうの button）・送信シートは使わない。
# D 自分の daemon（上の boss_home＝名簿の窓の外の 2 人・推しの行がある返事は "props" だけ）: 本物の GET /api/boss/drafts の 1 本が枠に出る・
#   名簿の外＝［入れる］が無い（［コピー］［見送る］だけ）・［コピー］はクリップボードへ（daemon が copied を数える）・［見送る］で daemon が
#   覚えて枠から消え、サーバーも出さない・/api/instruct は 0 件・数の記録に本文・宛先・id を書かない。
# E 固定の世界＋組んだ下書き（名簿の 2 人と名簿の外の 1 人・サーバーの make_draft で組む）: あなたの番の数に混ぜない・色の帯が無い・
#   名簿の外の行に［入れる］が無い・［入れる］＝その会話を選んで入力欄に置いてフォーカス（POST 0 件）→ 直して Enter で 1 件（受信箱の
#   実ファイル）→ 数える口へ数だけ・［コピー］・書きかけは 2 回押しで置き換える（間に名簿が届いても外れない）・欄を空にすると控えを外す・
#   ［入れる］のボタンを Enter で押して押し続けても送らない（入力欄はリピートの Enter を送らない）・見送りを覚えてもらえなければ行を戻す。
# F 名簿の届き方と、動いた・消えた下書き: 最初の名簿が届くまでは［入れる］が無い・置き換えの確認はほかの行が消えても外れない・作業中を
#   見た下書きは止まった後も出さない・名簿の最後の動きが返事より後の下書きは出さない・押している間に動いた／サーバーが出さなくなった
#   下書きは離したクリックでも入れない・見送りの保存待ちは［コピー］の返事では解けない。
BOSS_DRAFT_REPLIES = {
    "sess-fixture-0007": ("受託案件", "## 提案\n- 推し: 見積もりの表を直す\n", True),
    "sess-fixture-0002": ("制作本部(works)", "## 次の一手\n1. **推し**: README の 1 行を足す\n2. 表を整える\n", True),
    "f1a2b3c4-0000-4000-8000-000000000001": ("週報の下書き", "## 提案\n- おすすめ: 先週の数字と並べる\n", False),
}
DRAFT_BUTTONS = """(id) => [...document.querySelectorAll(`#app-boss-drafts [data-draft-id="${id}"] .app-boss-draft-acts button`)]
  .map((b) => b.dataset.draftAct)"""


def boss_draft_fixture(replies=None, world=None):
    """E・F の下書きの答え（GET /api/boss/drafts の形・文と id はサーバーの office_boss.make_draft で組む）。並びは渡した順。
    返事の終わり（finishedAt）は、名簿の人なら名簿の最後の動き（generatedAt − age＝その返事のあとに動いていない）。"""
    if str(ROOT / "server") not in sys.path:
        sys.path.insert(0, str(ROOT / "server"))
    import office_boss
    world = world or json.loads(BOSS_WORLD.read_text(encoding="utf-8"))
    ages = {r["session"]: r.get("age", 0) for r in world.get("roster") or []}
    rows = []
    for n, (sid, (name, reply, in_roster)) in enumerate((replies or BOSS_DRAFT_REPLIES).items()):
        made = office_boss.make_draft(sid, office_boss.reply_marks(reply), "ja")
        assert made, f"前提: 下書きが作れない {sid}"
        fin = int(world["generatedAt"] - ages[sid]) if in_roster else 1753799000 - n * 60
        rows.append({"id": made["id"], "session": sid, "sidHead": sid[:8], "name": name, "text": made["text"],
                     "finishedAt": fin, "inRoster": in_roster, "listening": in_roster, "state": "new"})
    return {"v": 1, "ok": True, "at": 1753800000, "drafts": rows}


def boss_draft_route(current, done, fail, hold=None):
    """E・F の /api/boss/* の差し替え（サーバーの代わり）: 送った・見送った id は次から出さない（drafts_state.json の代わり）・
    fail に事象の名を入れている間はその事象の保存を断る（429・本物の数える口の上限と同じ返事）・hold（事象の名 → リスト）に名のある
    事象は返事を止めて route をリストに置く（返すのは handler.answer(route)）。"""
    def answer(r):
        body = json.loads(r.request.post_data or "{}")
        if body.get("ev") in fail:
            return r.fulfill(status=429, content_type="application/json", body='{"ok": false, "error": "rate"}')
        if body.get("ev") in ("draft-sent", "draft-dismiss"):
            done.add(body.get("id"))
        return r.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    def handler(r):
        name = urlparse(r.request.url).path.rsplit("/", 1)[-1]
        if name == "event":
            ev = json.loads(r.request.post_data or "{}").get("ev")
            if hold is not None and ev in hold:
                hold[ev].append(r)
                return None
            return answer(r)
        value = current.get(name, {"ok": False})
        if name == "drafts" and value.get("ok"):
            value = {**value, "drafts": [d for d in value["drafts"] if d["id"] not in done]}
        return r.fulfill(status=200, content_type="application/json", body=json.dumps(value, ensure_ascii=False))

    handler.answer = answer
    return handler


def draft_events(seen):
    return [b for b in boss_posts(seen, "/api/boss/event") if str((b or {}).get("ev", "")).startswith("draft-")]


def wait_until(page, check, what, timeout=10):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, what
        page.wait_for_timeout(100)


def check_boss_drafts_live(context, port, home, errors):
    """D: 本物の daemon の下書き（名簿の外）＝［入れる］が無い・［コピー］・［見送る］を daemon が覚える・/api/instruct は 0 件。"""
    page = context.new_page()
    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
    page.on("console", lambda msg: errors.append(f"console.error: {msg.text}") if msg.type == "error" else None)
    boss_quiet_events(page)
    seen = boss_watch(page)
    page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
    page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
    page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
    page.locator("#app-boss-drafts").wait_for(state="visible", timeout=30000)
    real = boss_api(port, "/api/boss/drafts")
    sid, want = BOSS_SIDS["props"], "推しの案で進めてください（<b>門</b>を足す）"
    assert real["ok"] and [(d["session"], d["text"]) for d in real["drafts"]] == [(sid, want)], f"前提: 本物の下書きが違う: {real}"
    ident = real["drafts"][0]["id"]
    got = page.evaluate("""() => { const f = document.querySelector('#app-boss-drafts');
      return { n: f.querySelector('#app-boss-drafts-count').textContent,
        rows: [...f.querySelectorAll('.app-boss-draft')].map((r) => [r.querySelector('.app-boss-draft-name').textContent,
          r.querySelector('.app-boss-draft-text').textContent, r.querySelector('.app-boss-draft-note')?.textContent || '']),
        tags: f.querySelectorAll('b, img').length, pwned: window.bossPwned === 1, your: document.querySelector('#app-your-count').textContent }; }""")
    assert got == {"n": "1", "rows": [["週報の下書き", want, "一覧の外"]], "tags": 0, "pwned": False, "your": "0"}, f"下書きの枠: {got}"
    assert page.evaluate(DRAFT_BUTTONS, ident) == ["copy", "skip"], "名簿の外の行に［入れる］がある"
    # ［コピー］＝クリップボードへ（送らない）・本物の daemon が copied を数える（drafts_state.json の状態・stats.jsonl の行）
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=f"http://127.0.0.1:{port}")
    page.locator("#app-boss-drafts .app-boss-draft-copy").click()
    wait_until(page, lambda: page.evaluate("() => navigator.clipboard.readText()") == want, "［コピー］でクリップボードに文が入らない")
    wait_until(page, lambda: boss_api(port, "/api/boss/drafts")["drafts"][0]["state"] == "copied", "［コピー］の数が本物の daemon に残らない")
    # ⚙「ボスの下書きを出す」（明るい画面だけ・既定オン）: 切る → 枠がすぐ消える → サーバーも空（on: false・返事を読まない）→ 入れ直すと戻る
    with page.expect_response(lambda r: urlparse(r.url).path == "/api/boss/drafts", timeout=10000):
        page.locator("#btn-settings").click()                       # ⚙ を開くと、今の値を GET /api/boss/drafts の on で読み直す
    page.wait_for_function("() => !document.querySelector('#modalwrap').hidden", timeout=5000)
    box = page.locator("#set-bossDrafts")
    hint = page.locator("#set-bossDrafts-hint").text_content()
    assert box.is_checked() and hint == "返事の末尾をこの Mac の中だけで読みます", f"⚙ のボスの下書きが既定オンでない・補足が違う: {hint}"
    box.uncheck()
    wait_until(page, lambda: page.evaluate("() => document.querySelector('#app-boss-drafts').hidden"),
               "⚙ で切っても下書きの枠がすぐ消えない", timeout=5)
    off = boss_api(port, "/api/boss/drafts")
    assert (off.get("on"), off.get("drafts")) == (False, []), f"⚙ で切った後もサーバーが下書きを出す: {off}"
    saved = json.loads((home / "data" / "office_config.json").read_text(encoding="utf-8"))
    assert saved["boss"]["report"]["drafts"] is False, "⚙ で切った値が設定に残らない"
    box.check()
    page.wait_for_function("() => !document.querySelector('#app-boss-drafts').hidden", timeout=10000)
    back = boss_api(port, "/api/boss/drafts")
    assert back.get("on") is True and [d["id"] for d in back["drafts"]] == [ident], f"⚙ で入れ直しても戻らない: {back}"
    assert boss_posts(seen, "/api/boss/config") == [{"report": {"drafts": False}}, {"report": {"drafts": True}}], \
        f"⚙ が書いた設定: {boss_posts(seen, '/api/boss/config')}"
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#modalwrap').hidden", timeout=5000)
    # ［見送る］＝daemon が覚えて枠から消える（サーバーも出さない）
    page.locator("#app-boss-drafts .app-boss-draft-skip").click()
    page.wait_for_function("() => document.querySelector('#app-boss-drafts').hidden", timeout=10000)
    wait_until(page, lambda: boss_api(port, "/api/boss/drafts")["drafts"] == [], "見送った下書きをサーバーがまた出した")
    state = json.loads((home / ".claude" / "office_boss" / "drafts_state.json").read_text(encoding="utf-8"))
    assert state["drafts"][ident]["state"] == "dismissed" and set(state["drafts"][ident]) <= {"state", "at", "n", "sha"}, state
    events = draft_events(seen)
    assert [e["ev"] for e in events] == ["draft-copy", "draft-dismiss"] and all(e == {"ev": e["ev"], "id": ident} for e in events), \
        f"数える口: {events}"
    stats = (home / ".claude" / "office_boss" / "stats.jsonl").read_text(encoding="utf-8")
    assert want not in stats and sid not in stats and ident not in stats, "数の記録に本文・宛先・id が入った"
    assert not boss_posts(seen, "/api/instruct"), f"下書きの操作で指示を送った: {boss_posts(seen, '/api/instruct')}"
    page.close()
    print("  ✓ R143-S2b 本物の daemon の下書き（推しの行から固定の型・textContent）・名簿の外は［入れる］が無い（［コピー］［見送る］だけ）・"
          "［コピー］はクリップボードへ（daemon が copied を数える）・⚙「ボスの下書きを出す」で切ると枠がすぐ消えてサーバーも空・入れ直すと戻る・"
          "［見送る］は daemon が覚えて出さない・/api/instruct は 0 件")


def check_boss_drafts_fixture(context, port, home, errors):
    """E: 固定の世界と組んだ下書き（名簿の 2 人＋名簿の外の 1 人）＝入れる・直して送る・コピー・置き換えの確認・押しっぱなし・見送り。"""
    from ui_shot import boss_fixture
    world = json.loads(BOSS_WORLD.read_text(encoding="utf-8"))
    fx = boss_fixture("boss", world)
    drafts = boss_draft_fixture()
    ids = {d["session"]: d["id"] for d in drafts["drafts"]}
    texts = {d["session"]: d["text"] for d in drafts["drafts"]}
    current = {"world": world, "brief": fx["brief"], "report": fx["report"], "drafts": drafts}
    done, fail, page_errors = set(), set(), []
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=f"http://127.0.0.1:{port}")
    page = context.new_page()
    configure(page, world, page_errors, [])
    boss_quiet_events(page)
    page.unroute("**/api/office*")
    page.route("**/api/office*", lambda route: route.fulfill(status=200, content_type="application/json",
                                                             body=json.dumps(current["world"], ensure_ascii=False)))
    page.route("**/api/boss/*", boss_draft_route(current, done, fail))
    seen = boss_watch(page)
    page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
    page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
    page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
    page.locator("#app-boss-drafts").wait_for(state="visible", timeout=15000)
    rows_js = "() => [...document.querySelectorAll('#app-boss-drafts .app-boss-draft')].map((r) => r.dataset.draftId)"
    order = [ids[s] for s in BOSS_DRAFT_REPLIES]
    assert page.evaluate(rows_js) == order, f"枠の並び（サーバーのまま）: {page.evaluate(rows_js)}"
    turn = page.evaluate("""() => ({ your: document.querySelector('#app-your-count').textContent,
      rows: [...document.querySelectorAll('#app-attention-list .app-session-row')].map((r) => r.dataset.appSession) })""")
    assert turn["your"] == str(len(turn["rows"])) == "2" and not set(turn["rows"]) & set(BOSS_DRAFT_REPLIES), \
        f"下書きをあなたの番（数・行）に混ぜた: {turn}"
    style = page.evaluate("""() => { const f = document.querySelector('#app-boss-drafts'), all = [f, ...f.querySelectorAll('*')];
      const bars = all.filter((n) => { const s = getComputedStyle(n), w = parseFloat(s.borderLeftWidth);
        return w > 1 || (w > 0 && (s.borderLeftColor !== s.borderTopColor || s.borderLeftWidth !== s.borderTopWidth)); });
      const grads = all.filter((n) => /gradient/.test(getComputedStyle(n).backgroundImage));
      return { bars: bars.length, grads: grads.length, tags: f.querySelectorAll('b, img, i, svg').length }; }""")
    assert style == {"bars": 0, "grads": 0, "tags": 0}, f"下書きの枠に色の帯・グラデーション・飾りの要素: {style}"
    a, b, c = "sess-fixture-0007", "sess-fixture-0002", "f1a2b3c4-0000-4000-8000-000000000001"
    buttons = {s: page.evaluate(DRAFT_BUTTONS, ids[s]) for s in (a, b, c)}
    assert buttons == {a: ["insert", "copy", "skip"], b: ["insert", "copy", "skip"], c: ["copy", "skip"]}, \
        f"名簿の外の行に［入れる］がある／名簿の中の行に無い: {buttons}"
    print("  ✓ R143-S2b 下書きの枠＝あなたの番の下の別枠（並びはサーバーのまま・あなたの番の数と行に混ぜない・色の帯／グラデーションなし）・"
          "［入れる］は名簿の中の会話の行だけ")

    def row_button(sid, act):
        return page.locator(f'#app-boss-drafts [data-draft-id="{ids[sid]}"] .app-boss-draft-{act}')

    def instructs():
        return boss_posts(seen, "/api/instruct")

    # ［入れる］（名簿の人）＝その人の会話を選び、入力欄に置いてフォーカスするだけ → 直して Enter でちょうど 1 件
    row_button(a, "insert").click()
    page.wait_for_function(f"() => window.__office.debug.selected() === '{a}'", timeout=10000)
    time.sleep(0.5)
    assert not instructs(), "［入れる］で指示を送った"
    put = page.evaluate("() => ({ value: document.querySelector('#app-input').value, focus: document.activeElement?.id || null })")
    assert put == {"value": texts[a], "focus": "app-input"}, f"［入れる］で入力欄に置いていない: {put}"
    assert "下書きを入れました（送っていません）" in page.locator("#toast").inner_text()
    assert [(e["ev"], e["id"]) for e in draft_events(seen)] == [("draft-open", ids[a])]
    edited = texts[a] + " 急ぎで"
    page.locator("#app-input").press("End")
    page.keyboard.type(" 急ぎで")
    page.locator("#app-input").press("Enter")
    page.wait_for_function("() => document.querySelector('#app-input').value === ''", timeout=15000)
    time.sleep(0.5)
    assert instructs() == [{"session": a, "text": edited}], f"Enter で送った指示（ちょうど 1 件・直した文）: {instructs()}"
    inbox = wait_file(home / ".claude" / "office_inbox" / f"{a}.json")
    assert [item["text"] for item in inbox["items"]] == [edited], "受信箱の実ファイルの文が入力欄の文と違う"
    page.wait_for_function(f"() => !document.querySelector('[data-draft-id=\"{ids[a]}\"]')", timeout=10000)
    sent = draft_events(seen)[-1]
    assert sent["ev"] == "draft-sent" and sent["id"] == ids[a] and set(sent) == {"ev", "id", "edited", "ratio", "secs"} \
        and sent["edited"] is True and sent["ratio"] > 1, f"送れた回の数（本文なし）: {sent}"
    print("  ✓ R143-S2b ［入れる］＝その会話を選んで入力欄に置いてフォーカス（POST 0 件・知らせ「送っていません」）→ 直して Enter でちょうど 1 件"
          "（宛先と直した文・受信箱の実ファイル）→ 数える口へ数だけ・送った下書きは枠から消える")

    # ［コピー］＝クリップボードへ（送らない・copy を数える）
    row_button(b, "copy").click()
    wait_until(page, lambda: page.evaluate("() => navigator.clipboard.readText()") == texts[b], "［コピー］でクリップボードに文が入らない")
    assert "下書きをコピーしました（送っていません）" in page.locator("#toast").inner_text()
    time.sleep(0.4)
    assert len(instructs()) == 1, "［コピー］で指示を送った"
    assert (draft_events(seen)[-1]["ev"], draft_events(seen)[-1]["id"]) == ("draft-copy", ids[b])
    print("  ✓ R143-S2b ［コピー］＝クリップボードに文（POST 0 件・copy だけを数える）")

    # 書きかけの入力は確認 1 回（2 回押し）で置き換える（間に名簿が届いても外れない）・欄を空にすると控えを外す
    page.evaluate(f"() => window.__office.debug.select('{b}')")
    page.locator("#app-input").fill("書きかけの文")
    row_button(b, "insert").click()
    armed = page.evaluate(f"""() => ({{ value: document.querySelector('#app-input').value,
      label: document.querySelector('[data-draft-id="{ids[b]}"] .app-boss-draft-insert').textContent }})""")
    assert armed == {"value": "書きかけの文", "label": "置き換える"}, f"書きかけの入力を 1 回で置き換えた: {armed}"
    page.evaluate("w => window.__office.inject(w)", world)
    label = page.locator(f'[data-draft-id="{ids[b]}"] .app-boss-draft-insert').text_content()
    assert label == "置き換える", f"名簿の描き直しで置き換えの確認が外れた: {label}"
    row_button(b, "insert").click()
    assert page.locator("#app-input").input_value() == texts[b], "2 回目で置き換わらない"
    assert any(x["sid"] == b for x in boss_state(page)["dbg"]["drafts"]["bound"])
    page.locator("#app-input").fill("")
    assert not any(x["sid"] == b for x in boss_state(page)["dbg"]["drafts"]["bound"]), "欄を空にしても下書きの控えが残った"
    assert len(instructs()) == 1
    print("  ✓ R143-S2b 書きかけの入力は 2 回押しで置き換える（1 回目は札が「置き換える」・間に名簿が届いても外れない）・欄を空にすると控えを外す")

    # ［入れる］のボタンを Enter で押し、そのまま押し続けても送らない（入力欄はリピートの Enter を送らない）
    row_button(b, "insert").focus()
    page.keyboard.down("Enter")
    page.wait_for_function("() => document.activeElement?.id === 'app-input'", timeout=5000)
    for _ in range(3):
        page.keyboard.down("Enter")                                 # 押しっぱなし＝リピート（repeat: true）が入力欄へ届く
    page.keyboard.up("Enter")
    page.wait_for_timeout(500)
    held = page.evaluate("() => ({ value: document.querySelector('#app-input').value, sel: window.__office.debug.selected() })")
    assert len(instructs()) == 1 and held == {"value": texts[b], "sel": b}, \
        f"［入れる］のボタンを押し続けた Enter で送った: {instructs()} {held}"
    page.evaluate("""() => document.querySelector('#app-input').dispatchEvent(new KeyboardEvent('keydown',
      { key: 'Enter', bubbles: true, cancelable: true, repeat: true }))""")
    page.wait_for_timeout(500)
    assert len(instructs()) == 1, f"入力欄がリピートの Enter で送った: {instructs()}"
    page.locator("#app-input").fill("")
    print("  ✓ R143-S2b ［入れる］のボタンは Enter でも押せる・押し続けた Enter（入力欄へ届くリピート）では送らない")

    # ［見送る］: 覚えてもらえなかった（数える口が断った）＝行を戻して知らせる（同じ行でもう一度押せる）→ 覚えたら消える
    fail.add("draft-dismiss")
    row_button(c, "skip").click()
    page.wait_for_function("() => (document.querySelector('#toast')?.innerText || '').includes('見送りを覚えられませんでした')",
                           timeout=10000)
    back = page.evaluate(rows_js)
    assert back == [ids[b], ids[c]], f"見送りの保存に失敗しても行を戻さない: {back}"
    fail.discard("draft-dismiss")
    row_button(c, "skip").click()
    page.wait_for_function(f"() => !document.querySelector('[data-draft-id=\"{ids[c]}\"]')", timeout=5000)
    assert (draft_events(seen)[-1]["ev"], draft_events(seen)[-1]["id"]) == ("draft-dismiss", ids[c])
    assert page.evaluate(rows_js) == [ids[b]]
    assert len(instructs()) == 1, f"下書きの操作の間に、人の Enter のほかで指示が出た: {instructs()}"
    page.close()
    # 断られるのを確かめた見送りの 1 回（429）はブラウザが「Failed to load resource」と出す＝それだけは数えない
    errors.extend(e for e in page_errors if "status of 429" not in e)
    print("  ✓ R143-S2b ［見送る］（覚えてもらえなければ行を戻して知らせる）・/api/instruct は人の Enter の 1 件だけ")


BOSS_DRAFT_MOVES = {
    "sess-fixture-0002": ("制作本部(works)", "## 提案\n- 推し: 表の列を 1 つ減らす\n", True),
    "f1a2b3c4-0000-4000-8000-000000000001": ("週報の下書き", "## 提案\n- おすすめ: 先週の数字と並べる\n", False),
    "sess-fixture-0009": ("資料の整理", "## 提案\n- 推し: 見出しをそろえる\n", True),
    "sess-fixture-0007": ("受託案件", "## 提案\n- 推し: 見積もりの表を直す\n", True),
    "sess-fixture-0003": ("ログの整理", "## 提案\n- 推し: 古いログを畳む\n", True),
}


def boss_world_with(world, sid, **over):
    """固定の世界の写しで、会話 sid の名簿と社員の行（内訳の行も）だけを over で上書きする。"""
    out = deepcopy(world)
    for rec in out["roster"] + out["employees"]:
        for row in [rec] + list(rec.get("sessions") or []):
            if row.get("session") == sid:
                row.update(over)
    return out


def check_boss_drafts_moves(context, port, home, errors):
    """F: 最初の名簿の前・置き換えの確認と描き直し・動いた／消えた下書き・見送りの保存待ち（R143-S2b の見直し）。"""
    from ui_shot import boss_fixture
    base = boss_world_with(json.loads(BOSS_WORLD.read_text(encoding="utf-8")), "sess-fixture-0003", state="resting")
    fx = boss_fixture("boss", base)
    drafts = boss_draft_fixture(BOSS_DRAFT_MOVES, base)
    ids = {d["session"]: d["id"] for d in drafts["drafts"]}
    texts = {d["session"]: d["text"] for d in drafts["drafts"]}
    current = {"world": base, "brief": fx["brief"], "report": fx["report"], "drafts": drafts}
    done, hold, page_errors = set(), {}, []
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=f"http://127.0.0.1:{port}")
    page = context.new_page()
    configure(page, base, page_errors, [])
    boss_quiet_events(page)
    gate = {"open": False, "waiting": []}

    def office_route(route):
        if not gate["open"]:
            gate["waiting"].append(route)                           # 最初の名簿を止める（下書きの取り寄せは先に届く）
            return None
        return route.fulfill(status=200, content_type="application/json", body=json.dumps(current["world"], ensure_ascii=False))

    page.unroute("**/api/office*")
    page.route("**/api/office*", office_route)
    boss_route = boss_draft_route(current, done, set(), hold)
    page.route("**/api/boss/*", boss_route)
    seen = boss_watch(page)
    page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
    page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
    page.locator("#app-boss-drafts").wait_for(state="visible", timeout=30000)
    rows_js = "() => [...document.querySelectorAll('#app-boss-drafts .app-boss-draft')].map((r) => r.dataset.draftId)"
    inserts_js = "() => document.querySelectorAll('#app-boss-drafts .app-boss-draft-insert').length"

    def instructs():
        return boss_posts(seen, "/api/instruct")

    def opens(sid):
        return len([e for e in draft_events(seen) if e["ev"] == "draft-open" and e["id"] == ids[sid]])

    def reload_drafts():
        with page.expect_response(lambda r: urlparse(r.url).path == "/api/boss/drafts", timeout=10000):
            page.evaluate("() => window.__office.debug.bossDraftsReload()")
        page.wait_for_timeout(200)

    # 最初の名簿が届くまでは［入れる］が無い（押せない）→ 届いたら名簿の中の会話の行にだけ出る
    first = page.evaluate("() => ({ built: Boolean(window.__office?.debug?.world?.()), rows: document.querySelectorAll('#app-boss-drafts .app-boss-draft').length })")
    assert first == {"built": False, "rows": 5}, f"前提: 最初の名簿の前に下書きが出ている: {first}"
    assert page.evaluate(inserts_js) == 0, "最初の名簿の前に［入れる］を出した"
    gate["open"] = True
    for route in gate.pop("waiting"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(current["world"], ensure_ascii=False))
    page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
    page.wait_for_function(f"() => ({inserts_js})() === 4", timeout=10000)
    assert page.evaluate(DRAFT_BUTTONS, ids["f1a2b3c4-0000-4000-8000-000000000001"]) == ["copy", "skip"]
    print("  ✓ R143-S2b 最初の名簿が届くまでは［入れる］を出さない（押せない）・届いたら名簿の中の会話の行にだけ出す")

    # 置き換えの確認は、ほかの行が消えた描き直しでも外れない／作業中を見た下書きは、止まった後も出さない
    a, b, d, e = "sess-fixture-0002", "sess-fixture-0009", "sess-fixture-0007", "sess-fixture-0003"
    page.evaluate(f"() => window.__office.debug.select('{a}')")
    page.locator("#app-input").fill("書きかけ")
    page.locator(f'[data-draft-id="{ids[a]}"] .app-boss-draft-insert').click()
    assert page.locator(f'[data-draft-id="{ids[a]}"] .app-boss-draft-insert').text_content() == "置き換える"
    current["world"] = boss_world_with(base, b, state="working")
    page.evaluate("w => window.__office.inject(w)", current["world"])
    page.wait_for_function(f"() => !document.querySelector('[data-draft-id=\"{ids[b]}\"]')", timeout=5000)
    label = page.locator(f'[data-draft-id="{ids[a]}"] .app-boss-draft-insert').text_content()
    assert label == "置き換える", f"ほかの行が消えた描き直しで置き換えの確認が外れた: {label}"
    page.locator(f'[data-draft-id="{ids[a]}"] .app-boss-draft-insert').click()
    assert page.locator("#app-input").input_value() == texts[a], "置き換えの 2 回目で置き換わらない"
    page.locator("#app-input").fill("")
    current["world"] = base
    page.evaluate("w => window.__office.inject(w)", base)
    page.wait_for_timeout(300)
    assert ids[b] not in page.evaluate(rows_js), "作業中を見た下書きを、止まった後にまた出した"
    # 見ていない間に動いて止まった（名簿の最後の動きが返事の終わりより後）＝出さない
    current["world"] = boss_world_with(base, d, age=30)
    page.evaluate("w => window.__office.inject(w)", current["world"])
    page.wait_for_timeout(300)
    assert ids[d] not in page.evaluate(rows_js), "返事のあとに動いた会話の下書きを出した"
    print("  ✓ R143-S2b 置き換えの確認はほかの行が消えても外れない・作業中を見た下書きは止まった後も出さない・返事のあとに動いた会話の下書きは出さない")

    # 押している間にサーバーが出さなくなった下書き（描き直しは離すまで待つ・行の状態は即時）＝離したクリックでも入れない
    page.locator(f'[data-draft-id="{ids[e]}"] .app-boss-draft-insert').scroll_into_view_if_needed()
    box = page.locator(f'[data-draft-id="{ids[e]}"] .app-boss-draft-insert').bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    done.add(ids[e])
    reload_drafts()
    wait_until(page, lambda: ids[e] not in page.evaluate("() => window.__office.debug.boss().drafts.ids"),
               "押している間に、サーバーが出さなくなった下書きを行の状態から外さない", timeout=5)
    assert ids[e] in page.evaluate(rows_js), "前提: 押している間は描き直さない"
    page.mouse.up()
    page.wait_for_timeout(400)
    gone = page.evaluate("() => ({ value: document.querySelector('#app-input').value, sel: window.__office.debug.selected() })")
    assert gone["value"] == "" and opens(e) == 0, f"押している間にサーバーが出さなくなった下書きを、離したクリックで入れた: {gone}"
    page.wait_for_function(f"() => !document.querySelector('[data-draft-id=\"{ids[e]}\"]')", timeout=5000)
    # 押している間に会話が動いた＝離したクリックでも入れない（「この返事のあとに動きました」・会話へは移る）
    opened = opens(a)
    page.locator(f'[data-draft-id="{ids[a]}"] .app-boss-draft-insert').scroll_into_view_if_needed()
    box = page.locator(f'[data-draft-id="{ids[a]}"] .app-boss-draft-insert').bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    current["world"] = boss_world_with(boss_world_with(base, d, age=30), a, state="working")
    page.evaluate("w => window.__office.inject(w)", current["world"])
    assert ids[a] in page.evaluate(rows_js), "前提: 押している間は描き直さない"
    page.mouse.up()
    page.wait_for_timeout(400)
    stale = page.evaluate("() => ({ value: document.querySelector('#app-input').value, toast: document.querySelector('#toast')?.innerText || '' })")
    assert stale["value"] == "" and "この返事のあとに動きました" in stale["toast"], f"動いた後の古い下書きを入れた: {stale}"
    assert opens(a) == opened, "動いた後の下書きを入れたと数えた"
    page.wait_for_function(f"() => !document.querySelector('[data-draft-id=\"{ids[a]}\"]')", timeout=5000)
    print("  ✓ R143-S2b 押している間にサーバーが出さなくなった・会話が動いた下書きは、離したクリックでも入れない")

    # 見送りの保存待ちは［コピー］の返事では解けない（［コピー］→［見送る］の順で押し、返事は［コピー］が先）
    c = "f1a2b3c4-0000-4000-8000-000000000001"
    hold["draft-copy"], hold["draft-dismiss"] = [], []
    page.locator(f'[data-draft-id="{ids[c]}"] .app-boss-draft-copy').click()
    wait_until(page, lambda: len(hold["draft-copy"]) == 1, "［コピー］の数える口へ行かない")
    page.locator(f'[data-draft-id="{ids[c]}"] .app-boss-draft-skip').click()
    wait_until(page, lambda: len(hold["draft-dismiss"]) == 1, "［見送る］の数える口へ行かない")
    page.wait_for_function(f"() => !document.querySelector('[data-draft-id=\"{ids[c]}\"]')", timeout=5000)
    boss_route.answer(hold["draft-copy"].pop())
    page.wait_for_timeout(300)
    reload_drafts()
    assert ids[c] not in page.evaluate(rows_js), "見送りの保存待ちが［コピー］の返事で解けた（見送った行がまた出た）"
    boss_route.answer(hold["draft-dismiss"].pop())
    hold.clear()
    page.wait_for_timeout(300)
    reload_drafts()
    assert ids[c] not in page.evaluate(rows_js), "見送った下書きがまた出た"
    assert not instructs(), f"F の間に指示が出た: {instructs()}"
    page.close()
    errors.extend(page_errors)
    print("  ✓ R143-S2b 見送りの保存待ちは見送りの返事だけが解く（［コピー］の返事では解けない）・F の間の /api/instruct は 0 件")


def check_boss_drafts_setting(context, port, errors):
    """G: ⚙「ボスの下書きを出す」の守り＝固定時刻の見本とデモでは書かない（チェックは戻して知らせる・POST 0 件）・書けなかった
    （止め札で 200 の ok:false）ときはチェックを戻して知らせ、枠はそのまま。"""
    from ui_shot import boss_fixture
    world = json.loads(BOSS_WORLD.read_text(encoding="utf-8"))
    fx = boss_fixture("boss", world)
    current = {"world": world, "brief": fx["brief"], "report": fx["report"], "drafts": boss_draft_fixture()}

    def open_setting(page):
        page.locator("#btn-settings").click()
        wait_until(page, lambda: page.evaluate("() => !document.querySelector('#modalwrap').hidden"), "⚙ が開かない")
        box = page.locator("#set-bossDrafts")
        assert box.is_checked(), "⚙ のボスの下書きが既定オンでない"
        return box

    # デモの頁は辞書が en になることがある＝知らせはどちらの言葉でも認める
    for label, query, why in (("固定時刻", "?ui=app&t=3.2&boss=drafts", ("固定時刻の見本の画面では設定を保存しません",)),
                              ("デモ", "?ui=app&demo=1", ("これはデモです", "This is the demo"))):
        page_errors = []
        page = context.new_page()
        configure(page, world, page_errors, [])
        boss_quiet_events(page)
        page.route("**/api/boss/*", boss_draft_route(current, set(), set()))
        seen = boss_watch(page)
        page.goto(f"http://127.0.0.1:{port}/{query}")
        page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
        before = len(seen)
        box = open_setting(page)
        box.click()
        # 固定時刻の頁は rAF を止めている＝wait_for_function（rAF で見直す）は使わず、こちらから見直す
        wait_until(page, lambda: any(w in page.evaluate("() => document.querySelector('#toast')?.innerText || ''") for w in why),
                   f"{label}: 書けないことを知らせない")
        assert box.is_checked(), f"{label}: 書けないのにチェックを戻さない"
        assert not boss_posts(seen, "/api/boss/config"), f"{label}の頁で設定を書いた: {boss_posts(seen, '/api/boss/config')}"
        touched = [(m, p) for m, p, _ in seen[before:] if p.startswith("/api/boss/")]
        assert not touched, f"{label}の頁の ⚙ がボスの口を引いた: {touched}"
        page.close()
        errors.extend(page_errors)

    # 書けなかった（止め札 OFFICE_BOSS=0 の本物の答え＝200 の { ok: false }）＝チェックを戻して知らせる・枠はそのまま（切ったことにしない）
    page_errors = []
    page = context.new_page()
    configure(page, world, page_errors, [])
    boss_quiet_events(page)
    page.route("**/api/boss/*", boss_draft_route({**current, "config": {"v": 1, "ok": False, "disabled": True, "why": "env-off"}},
                                                 set(), set()))
    seen = boss_watch(page)
    page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
    page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
    page.locator("#app-boss-drafts").wait_for(state="visible", timeout=15000)
    box = open_setting(page)
    box.click()
    wait_until(page, lambda: "ボスの下書きの設定を保存できませんでした" in page.evaluate("() => document.querySelector('#toast')?.innerText || ''"),
               "⚙ の保存が 200 の ok:false で断られたのに知らせない")
    shown = page.evaluate("() => !document.querySelector('#app-boss-drafts').hidden")
    assert box.is_checked() and shown, f"保存できなかったのにチェックを戻さない／枠を隠した: {box.is_checked()} {shown}"
    assert boss_posts(seen, "/api/boss/config") == [{"report": {"drafts": False}}], f"⚙ が書こうとした設定: {boss_posts(seen, '/api/boss/config')}"
    page.close()
    errors.extend(page_errors)
    print("  ✓ R143-S2b ⚙「ボスの下書きを出す」は固定時刻の見本とデモでは書かない（チェックを戻して知らせる・POST 0 件）・"
          "書けなければチェックを戻して知らせ、枠はそのまま")


# 12/01（本人の選び「押したら開く通知に替える」）: このブラウザの通知を許した頁は brief を ?notify=1 で取り、渡された知らせを引き取れたら
# （POST /api/boss/notice の show:true）通知に出す＝押すと openBoss("notify")。許すのはパネルの［通知を許可する］だけ。
# ブラウザの通知はスタブ（作られた通知を控え、押すのはこちら）・brief の知らせと引き取りの答えは本物の daemon の答えに足す／横取りする。
BOSS_NOTIFY_STUB = """(() => {
  const start = %s;
  class Note {
    constructor(title, opts) { this.title = title; this.opts = opts || {}; this.closed = false; window.__bossNotes.push(this); }
    close() { this.closed = true; }
  }
  Note.permission = start;
  Note.requestPermission = () => { window.__bossAsked = (window.__bossAsked || 0) + 1; Note.permission = 'granted'; return Promise.resolve('granted'); };
  window.__bossNotes = [];
  window.Notification = Note;
})();"""


def check_boss_notice(context, port, errors):
    note = {"id": "2026-12-01-ring", "title": "ボス", "body": "止まった 0 · 終わった 2 · AI オフィスの『ボス』を開く", "quiet": False}

    def open_page(start, give, show):
        page = context.new_page()
        page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
        page.on("console", lambda msg: errors.append(f"console.error: {msg.text}") if msg.type == "error" else None)
        boss_quiet_events(page)
        log = {"brief": [], "claims": []}

        def brief_route(route):
            res = route.fetch()
            data = res.json()
            flagged = "notify=1" in urlparse(route.request.url).query
            log["brief"].append(flagged)
            if flagged and give:
                data = {**data, "notice": give}
            route.fulfill(response=res, body=json.dumps(data, ensure_ascii=False))

        def claim_route(route):
            log["claims"].append(json.loads(route.request.post_data or "null"))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "show": show}))

        page.route("**/api/boss/brief*", brief_route)
        page.route("**/api/boss/notice", claim_route)
        page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
        page.add_init_script(BOSS_NOTIFY_STUB % json.dumps(start))
        page.goto(f"http://127.0.0.1:{port}/?ui=app&seed=11")
        page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
        page.locator("#app-boss-row").wait_for(state="visible", timeout=30000)
        return page, log

    # まだ聞いていない頁: 旗なしで取る・パネルに［通知を許可する］→ 押すと許可を聞き、旗つきで取り直す（引き取れない知らせは出さない）
    page, log = open_page("default", note, False)
    assert log["brief"] and not any(log["brief"]), f"許す前に ?notify=1 で取った: {log['brief']}"
    page.locator("#app-boss-row").click()
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    allow = page.locator("#app-boss-panel .app-boss-notify-allow")
    assert allow.inner_text() == "通知を許可する", f"パネルに許可のボタンが無い: {page.locator('#app-boss-panel').inner_text()[-200:]}"
    allow.click()
    page.wait_for_function("() => !document.querySelector('#app-boss-panel .app-boss-notify-allow')", timeout=10000)
    wait_until(page, lambda: log["claims"], "許した後に旗つきで取り直して知らせを引き取ろうとしない")
    time.sleep(0.3)
    got = page.evaluate("() => ({ asked: window.__bossAsked, notes: window.__bossNotes.length, text: document.querySelector('#app-boss-panel').innerText })")
    assert got["asked"] == 1 and got["notes"] == 0 and "押すとこの報告が開く通知で届きます" in got["text"], f"許した後の画面: {got}"
    assert log["claims"] == [{"id": note["id"]}] and log["brief"][-1] is True, f"引き取りの口へ送った物・取り方: {log}"
    page.close()
    print("  ✓ 12/01 通知: 許す前は ?notify=1 なしで取る・パネルの［通知を許可する］で許可を聞き旗つきで取り直す・引き取れない知らせ（show:false）は出さない")

    # 許した頁: 知らせを引き取れたら通知（題・本文・tag・音あり）・押すと前へ出てパネル（via＝notify）・同じ知らせは 2 回試さない
    page, log = open_page("granted", note, True)
    wait_until(page, lambda: page.evaluate("() => window.__bossNotes.length") == 1, "引き取れた知らせを通知に出さない")
    shown = page.evaluate("() => { const n = window.__bossNotes[0]; return { title: n.title, opts: n.opts }; }")
    assert shown == {"title": note["title"], "opts": {"body": note["body"], "tag": f"aioffice-boss-{note['id']}", "silent": False}}, \
        f"通知の中身: {shown}"
    assert log["brief"][0] is True and log["claims"] == [{"id": note["id"]}], f"許した頁の取り方・引き取り: {log}"
    seen = boss_watch(page)
    page.evaluate("() => window.__bossNotes[0].onclick()")
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    st = boss_state(page)
    closed = page.evaluate("() => window.__bossNotes[0].closed")
    assert st["dbg"]["lastVia"] == "notify" and st["flag"] == "1" and closed, f"通知を押してもパネルが開かない: {st} closed={closed}"
    time.sleep(0.3)
    assert [b.get("via") for b in boss_posts(seen, "/api/boss/event")] == ["notify"], f"数える口の入口: {boss_posts(seen, '/api/boss/event')}"
    page.evaluate("() => window.__bossNotes[0].onclick()")                  # 開いたままのパネルへ通知から戻った（見直し 1 回目）
    time.sleep(0.3)
    assert boss_state(page)["open"] and [b.get("via") for b in boss_posts(seen, "/api/boss/event")] == ["notify", "notify"], \
        f"開いたままのパネルへ通知から戻った回を数えない: {boss_posts(seen, '/api/boss/event')}"
    page.close()
    print("  ✓ 12/01 通知: 引き取れた知らせだけを通知に出す（題・本文・tag・音あり）・押すとパネルが開いて入口は notify・通知は閉じる・開いたままでも押した回を数える")

    # 止めた頁: 旗なしで取る・パネルには止まっている 1 行だけ（ボタンなし）
    page, log = open_page("denied", note, True)
    page.locator("#app-boss-row").click()
    page.wait_for_function("() => window.__office.debug.boss().open", timeout=10000)
    text = page.locator("#app-boss-panel").inner_text()
    assert "このブラウザの通知が止まっています" in text and not page.locator("#app-boss-panel .app-boss-notify-allow").count(), \
        f"止めた頁のパネル: {text[-200:]}"
    assert not any(log["brief"]) and not log["claims"] and page.evaluate("() => window.__bossNotes.length") == 0, f"止めた頁が知らせを受けた: {log}"
    page.close()
    print("  ✓ 12/01 通知: ブラウザで止めた頁は旗なしで取り、知らせを受けない（パネルは止まっている 1 行だけ）")


def check_boss(browser, errors):
    """R143-S2a・S2b の節（上の見出しの全部）。自分の daemon と一時 HOME で回す。"""
    TMP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="app-smoke-boss-", dir=TMP) as temp:
        home = boss_home(pathlib.Path(temp))
        port = free_port()
        proc = start_server(port, home, {
            "HOME": str(home), "OFFICE_DATA": str(home / "data"), "OFFICE_CONFIG": str(home / "data" / "office_config.json"),
            "OFFICE_LANG": "ja", "OFFICE_AGENTS_CLI": "0", "OFFICE_IDENTITY": "0", "OFFICE_SOURCES_CODEX": "0",
            "OFFICE_FAKE_MAC_IDLE": "0", "OFFICE_FAKE_NOTIFY": str(home / "notify.log"),
            "OFFICE_OPENCLAW_FIXTURE": str(home / "missing-openclaw.json")})
        try:
            context = browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
            check_boss_live(context, port, home, errors)
            check_boss_fixture(context, port, errors)
            check_boss_fixed(context, port, errors)
            check_boss_drafts_live(context, port, home, errors)        # R143-S2b（本物の daemon の下書き・名簿の外・コピー・見送り）
            check_boss_drafts_fixture(context, port, home, errors)     # R143-S2b（入れる・直して送る・コピー・置き換え・押しっぱなし・見送り）
            check_boss_drafts_moves(context, port, home, errors)       # R143-S2b（最初の名簿の前・描き直し・動いた／消えた下書き・保存待ち）
            check_boss_drafts_setting(context, port, errors)           # R143-S2b（⚙ の切り替え＝固定時刻・デモでは書かない・書けなければ戻す）
            check_boss_notice(context, port, errors)                   # 12/01（押したら開く通知・許可のボタン・止めた頁）
            context.close()
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def main_boss():
    """`--only-boss`: R143-S2a・S2b の節だけを回す（守りの変異を当てて赤を確かめる検査用・自分の daemon・一時 home）。"""
    from playwright.sync_api import sync_playwright

    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=SWIFTSHADER)
        check_boss(browser, errors)
        browser.close()
    assert not errors, "ブラウザのエラー: " + " | ".join(errors[:8])
    print("  ✓ console.error / pageerror 0")
    return 0


def main():
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    roster = world["roster"]
    expected_sessions = {
        brief["session"]
        for project in roster
        for brief in (project.get("sessions") or [{"session": project["session"]}])
    }
    target = next(p for p in roster if p["state"] == "working" and not p.get("attention"))
    session = target["session"]
    # attention の搬送値で数える。question がなくても attention な許可まちは含める。
    attention = [p for p in roster if p.get("attention") or p.get("approvalMin", 0) > 0
                 or p.get("question") or p.get("ask")]
    errors, activity_calls = [], []
    TMP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="app-smoke-", dir=TMP) as temp:
        home = pathlib.Path(temp)
        port = free_port()
        proc = start_server(port, home)
        url = f"http://127.0.0.1:{port}/?ui=app&seed=11"
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=SWIFTSHADER)
                check_floor(browser, url, errors)
                context = browser.new_context(viewport=VIEWPORT, device_scale_factor=1)
                fixed = context.new_page()
                measured_at = 1754000000
                usage_board = {"generatedAt": measured_at, "providers": [
                    {"id": "claude", "kind": "tokens", "status": "ok", "tokens": {"byModel": {}},
                     "subscription": {"fiveHour": {"pct": 100, "resetsAt": measured_at + 7200},
                                      "sevenDay": {"pct": 61}, "staleSec": 120}},
                    {"id": "codex", "kind": "gauge", "status": "ok", "usedPercent": 80,
                     "windowMinutes": 10080, "resetsAt": measured_at + 7200, "sourceMtime": measured_at - 1200}]}
                configure(fixed, world, errors, activity_calls, status_board=usage_board)
                guard_room_storage(fixed)
                fixed.goto(url + "&t=3.2")
                fixed.wait_for_function("window.__office && window.__office.ready", timeout=30000)
                assert fixed.locator(".ui-app").count() == 1, "app が mount されていない"
                check_usage(fixed)
                assert fixed.locator('#app-room > .app-room-layer[data-room="3d"] canvas:visible').count() == 1, "3D の部屋に canvas がない"
                assert room_mode(fixed) == "3d", "部屋の既定が 3D でない"
                assert fixed.locator("#app-room[data-room-pip='1'] .app-room-pip").is_visible(), "小窓が既定で出ない"
                assert fixed.locator('.app-room-pip-view[data-room="pixel"] canvas:visible').count() == 1, "3D の小窓がドット絵でない"
                assert_room_storage_untouched(fixed, "固定時刻の初期表示")
                rows = fixed.locator(".app-session-row[data-app-session]")
                assert rows.count() >= len(expected_sessions), "左の一覧にセッションが足りない"
                sessions = set(rows.evaluate_all("rows => rows.map(r => r.dataset.appSession)"))
                assert sessions == expected_sessions, "セッション一覧が固定ワールドと異なる"
                assert int(fixed.locator("#app-your-count").inner_text()) == len(attention), "あなたの番の数が違う"
                displayed_name = fixed.locator(f'.app-session-row[data-app-session="{session}"] .app-row-name').first.inner_text()
                fixed.locator("#app-search").fill(displayed_name)
                assert fixed.locator(f'.app-session-row[data-app-session="{session}"]:visible').count() > 0
                fixed.locator("#app-search").fill("")
                assert not activity_calls, "固定時刻の画面が activity を取得した"
                print("  ✓ app の mount・左の一覧・あなたの番・検索・主の 3D とドット絵の小窓・固定時刻の取得抑止")

                # 代表と同じプロジェクトにいる別セッション 1 件だけにモデルと effort を載せる。
                tagged = deepcopy(world)
                project = next(p for p in tagged["roster"] if len(p.get("sessions", [])) > 1)
                brief = next(s for s in project["sessions"] if s["session"] != project["session"])
                tools = json.loads((ROOT / "ui/core/tools.json").read_text(encoding="utf-8"))
                claude = next(tool for tool in tools if tool["id"] == "claude")
                model = claude["models"][0]
                brief.update(vendor=claude["id"], model=model["id"], effort="xhigh")
                fixed.evaluate("w => window.__office.inject(w)", tagged)
                tagged_row = fixed.locator(f'#app-sidebar [data-app-session="{brief["session"]}"]')
                tagged_row.click()
                badge = fixed.locator("#app-tool-badge")
                assert badge.is_visible() and badge.inner_text() == f'{claude["label"]} · {model["short"]} · xhigh'
                assert badge.get_attribute("title") == "週の枠 残り 39%"
                assert tagged_row.locator(".app-row-vendor").inner_text() == f'Claude · {model["short"]}'
                lead_row = fixed.locator(f'#app-sidebar [data-app-session="{project["session"]}"]')
                assert lead_row.locator(".app-row-vendor").inner_text() == "Claude"
                brief.update(vendor="codex", model="")
                fixed.evaluate("w => window.__office.inject(w)", tagged)
                assert badge.get_attribute("title") == "週の枠 残り 20% · 20分前の値"
                assert badge.evaluate("e => getComputedStyle(e).color") == "rgb(194, 65, 12)"
                fixed.evaluate("w => window.__office.inject(w)", world)
                assert badge.inner_text() == claude["label"] and tagged_row.locator(".app-row-vendor").inner_text() == "Claude"
                print("  ✓ 選んだ会話は道具・モデル・effort、一覧は道具・モデル。値が消えると道具名だけに戻る")

                # R124: 一覧の選択を主の札と小窓の寄りにそろえる。キーによる小窓の交換では選択を変えない。
                fixed.locator(f'.app-session-row[data-app-session="{session}"]').first.click()
                assert selected(fixed) == session, "固定時刻の一覧で人を選べない"
                check_room_labels(fixed, session)
                selected_label = fixed.locator(f'.app-room-label.is-selected[data-agent="{session}"]')
                assert selected_label.is_visible(), "選んだ人の名札が主の絵にない"
                assert fixed.locator(".app-room-label.is-attention").count() > 0, "あなたの番の名札に朱の class がない"
                assert fixed.locator(".app-room-label").count() <= 4, "名札が 4 枚を超えた"
                assert selected_label.evaluate("e => getComputedStyle(e).pointerEvents") == "none", "名札がクリックを遮る"
                pip_position = fixed.locator('.app-room-pip-view[data-room="pixel"] canvas').evaluate("e => [e.style.left, e.style.top]")
                another_session = next(s for s in sorted(expected_sessions) if s != session)
                fixed.locator(f'.app-session-row[data-app-session="{another_session}"]').first.click()
                assert fixed.locator(f'.app-room-label.is-selected[data-agent="{another_session}"]').is_visible(), "一覧の再選択が名札に反映されない"
                assert fixed.locator('.app-room-pip-view[data-room="pixel"] canvas').evaluate("e => [e.style.left, e.style.top]") != pip_position, \
                    "一覧の再選択でドット絵の小窓の寄りが替わらない"
                fixed.locator(".app-room-pip-swap").press("Enter")
                assert room_mode(fixed) == "pixel", "小窓を押しても主がドット絵にならない"
                assert fixed.locator('.app-room-pip-view[data-room="3d"] canvas:visible').count() == 1, "小窓が 3D に入れ替わらない"
                assert fixed.locator("#app-room-pixel").get_attribute("aria-pressed") == "true", "小窓の交換と切替ボタンの aria-pressed がずれた"
                assert fixed.locator("#app-room-3d").get_attribute("aria-pressed") == "false", "交換後も 3D の切替が選択中"
                assert selected(fixed) == another_session, "小窓のキー操作が主の人選択に伝わった"
                assert fixed.locator(f'.app-room-label.is-selected[data-agent="{another_session}"]').is_visible(), "主の入替後に選んだ人の札が消えた"
                pixel_points = fixed.evaluate("""(ids) => {
                  const host = document.querySelector('#app-room').getBoundingClientRect();
                  const canvas = document.querySelector('#app-room > .app-room-layer[data-room="pixel"] canvas').getBoundingClientRect();
                  return ids.flatMap(id => {
                    const p = window.__office.debug.agentPoint(id);
                    return p ? [{id, x: (p.left + host.left - canvas.left) / canvas.width,
                      y: (p.top + host.top - canvas.top) / canvas.height}] : [];
                  });
                }""", sorted(expected_sessions))
                fixed.locator(".app-room-pip-hide").click()
                assert fixed.locator("#app-room").get_attribute("data-room-pip") == "0", "小窓を隠せない"
                assert not fixed.locator(".app-room-pip").is_visible(), "畳んだ小窓が残った"
                assert fixed.locator(".app-room-pip-show").is_visible(), "畳んだ位置に小窓ボタンがない"
                fixed.locator(".app-room-pip-show").click()
                assert fixed.locator(".app-room-pip").is_visible(), "小窓ボタンで戻せない"
                fixed.locator(".app-room-pip-swap").press("Enter")
                assert room_mode(fixed) == "3d", "小窓を押して主を 3D に戻せない"
                # 主のドット絵で得た照準を同じ canvas の小窓へ写し、選択中以外の人をクリックする。
                pip_target = fixed.evaluate("""({points, selected}) => {
                  const view = document.querySelector('.app-room-pip-view').getBoundingClientRect();
                  const canvas = document.querySelector('.app-room-pip-view canvas').getBoundingClientRect();
                  const hide = document.querySelector('.app-room-pip-hide').getBoundingClientRect();
                  return points.filter(p => p.id !== selected).map(p => ({id: p.id,
                    x: canvas.left + p.x * canvas.width, y: canvas.top + p.y * canvas.height}))
                    .find(p => p.x > view.left + 4 && p.x < view.right - 4 &&
                      p.y > view.top + 4 && p.y < view.bottom - 4 &&
                      !(p.x >= hide.left && p.x <= hide.right && p.y >= hide.top && p.y <= hide.bottom));
                }""", {"points": pixel_points, "selected": another_session})
                assert pip_target, "小窓で選択を検査する別の人が見つからない"
                fixed.mouse.click(pip_target["x"], pip_target["y"])
                assert room_mode(fixed) == "pixel", "小窓の人を押しても主がドット絵にならない"
                assert selected(fixed) == pip_target["id"], "小窓で押した人と選択がそろわない"
                assert fixed.locator(f'.app-room-label.is-selected[data-agent="{pip_target["id"]}"]').is_visible(), "小窓で選んだ人の名札がない"
                assert fixed.locator(f'.app-session-row.is-selected[data-app-session="{pip_target["id"]}"]').count() > 0, "小窓の選択が一覧に反映されない"
                fixed.locator("#app-room-3d").click()
                fixed.locator(".app-room-pip-hide").click()
                main_target = session if selected(fixed) != session else another_session
                main_point = fixed.evaluate("""id => {
                  const p = window.__office.debug.agentPoint(id);
                  const r = document.querySelector('#app-room').getBoundingClientRect();
                  return p && {x: r.left + p.left, y: r.top + p.top};
                }""", main_target)
                assert main_point, "主の 3D の人の照準がない"
                fixed.mouse.move(main_point["x"], main_point["y"])
                assert fixed.locator(f'#app-sidebar .is-hovered[data-app-session="{main_target}"]').count() == 1
                assert fixed.locator(f'.app-room-label.is-hovered[data-agent="{main_target}"]').is_visible()
                fixed.mouse.click(main_point["x"], main_point["y"])
                assert selected(fixed) == main_target, "主の 3D で押した人と選択がそろわない"
                assert fixed.locator(f'.app-room-label.is-selected[data-agent="{main_target}"]').is_visible(), "主で選んだ人の名札がない"
                assert fixed.locator(f'.app-session-row.is-selected[data-app-session="{main_target}"]').count() > 0, "主の選択が一覧に反映されない"
                fixed.locator(".app-room-pip-show").click()
                assert_room_storage_untouched(fixed, "固定時刻の小窓操作")

                # 最大数は 5 人以上が待つ実データを注入して検査する。
                crowded = json.loads(json.dumps(world))
                for project in crowded["roster"]:
                    project["attention"] = True
                    for brief in project.get("sessions", []):
                        brief["attention"] = True
                for employee in crowded.get("employees", []):
                    employee["attention"] = True
                fixed.evaluate("w => window.__office.inject(w)", crowded)
                assert fixed.locator(".app-island-sign:visible").count() == 0, "着席者がゼロでも島の看板が残った"
                assert fixed.locator("#app-room-legend button").count() == 9
                assert fixed.locator(".app-room-label").count() == 4, "待つ人が多いときの名札が 4 枚でない"
                assert fixed.locator(".app-room-label.is-attention").count() == 4, "待つ人の名札から朱の class が抜けた"
                # R124 検収: 隣の机の人どうしの名札が重なって、選んだ人の札が隠れていた（本番の実データで 6px 差）＝見えている札は互いに重ならない
                overlap = fixed.evaluate("""() => {
                    const r = [...document.querySelectorAll('#app-room .app-room-label')].filter((l) => !l.hidden).map((l) => l.getBoundingClientRect());
                    for (let i = 0; i < r.length; i++) for (let j = i + 1; j < r.length; j++) {
                        const a = r[i], b = r[j];
                        if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) return [i, j];
                    }
                    return null;
                }""")
                assert overlap is None, f"名札どうしが重なった: {overlap}"
                fixed.evaluate("w => window.__office.inject(w)", world)
                print("  ✓ 小窓の交換・aria-pressed 同期・隠す/戻す・一覧/主/小窓の選択同期・選択の名札と寄り・あなたの番の朱・名札は最大 4 で互いに重ならない・固定時刻の保存読み書き 0")

                # R135: 右の列の部屋（3D・ドット絵）が窓を埋める → ［大きく］で部屋が中央と右の列を占める（左の一覧は残す・人の一覧は横）→
                # 大きく開いた窓も埋める → Esc・ダブルクリック・［戻る］で戻る。固定時刻は形の記憶を読み書きしない（guard_room_storage）
                m3 = room_fill(fixed, "R135 右の列の 3D", min_span=0.82)
                normal3d = wide_state(fixed)     # R149: ドット絵の窓は絵の比（16:9）で丈が変わる＝戻った先（3D）の形はここで控える
                fixed.locator("#app-room-pixel").click()
                mp = room_fill(fixed, "R135 右の列のドット絵", min_span=0.5, pixel_area=0.95)
                normal = wide_state(fixed)
                assert normal["room"][3] - normal["room"][1] < normal3d["room"][3] - normal3d["room"][1], f"右の列のドット絵の窓が絵の比へ縮んでいない: {normal['room']}（3D {normal3d['room']}）"
                assert not normal["wide"] and normal["text"] == "大きく" and normal["pressed"] == "false", f"既定が通常の形でない: {normal}"
                fixed.locator("#app-room-expand").click()
                w = wide_state(fixed)
                assert w["wide"] and w["cls"] and w["centerInert"] and w["pressed"] == "true" and w["text"] == "戻る", f"［大きく］で開かない: {w}"
                assert w["details"][0] == 264 and w["details"][2] == w["iw"] and w["details"][1] == 0 and w["details"][3] == w["ih"], \
                    f"部屋が中央と右の列を占めない（左の一覧 264px は残す）: {w['details']}"
                assert (w["room"][2] - w["room"][0]) * (w["room"][3] - w["room"][1]) >= 3 * (normal["room"][2] - normal["room"][0]) * (normal["room"][3] - normal["room"][1]), \
                    f"大きく開いた部屋の窓が大きくならない: {normal['room']} → {w['room']}"
                # R149: ドット絵（16:9）の間は人の一覧を部屋の下へ回す（横に置くと部屋の窓が縦長になり、絵の上下が空く）。3D は横のまま（下で見る）
                assert w["people"][1] >= w["room"][3] - 1 and w["people"][2] <= w["iw"] and w["people"][3] <= w["ih"] and w["people"][3] - w["people"][1] >= 119, \
                    f"ドット絵を大きく開いた時に、人の一覧が部屋の下に無い（か 120px に足りない）: 部屋 {w['room']}・一覧 {w['people']}"
                ratio = (w["room"][2] - w["room"][0]) / max(1, w["room"][3] - w["room"][1])
                assert abs(ratio - 512 / 288) <= 0.03, f"大きく開いたドット絵の窓が絵の比（16:9）でない: {w['room']}（比 {ratio:.3f}）"
                assert w["center"] == normal["center"], f"覆った会話の列の寸法が変わった（下書き・スクロールを失う作り）: {normal['center']} → {w['center']}"
                mpw = room_fill(fixed, "R135 大きく開いたドット絵", min_span=0.6, pixel_area=0.95)
                check_desk_signs(fixed)
                assert 0 < fixed.locator(".app-room-label:visible").count() <= 6
                fixed.locator("#app-room-3d").click()
                m3w = room_fill(fixed, "R135 大きく開いた 3D", min_span=0.82)
                w3 = wide_state(fixed)
                assert w3["people"][0] >= w3["room"][2] - 1 and w3["people"][2] <= w3["iw"], f"3D を大きく開いた時に、人の一覧が部屋の横に無い: 部屋 {w3['room']}・一覧 {w3['people']}"
                assert 0 < fixed.locator(".app-room-label:visible").count() <= 6
                stats = fixed.evaluate("window.__office.stats()")
                assert stats["drawCalls"] <= 300 and stats["materials"] <= 64, stats
                fixed.keyboard.press("Escape")
                assert not wide_state(fixed)["wide"], "Esc で大きく開いた形から戻らない"
                room_box = fixed.locator("#app-room").bounding_box()
                fixed.mouse.dblclick(room_box["x"] + 24, room_box["y"] + 24)
                assert wide_state(fixed)["wide"], "部屋のダブルクリックで大きく開かない"
                room_box = fixed.locator("#app-room").bounding_box()
                fixed.mouse.dblclick(room_box["x"] + 24, room_box["y"] + 24)
                assert not wide_state(fixed)["wide"], "大きく開いた部屋のダブルクリックで戻らない"
                fixed.locator("#app-room-expand").click()
                fixed.locator("#app-room-expand").click()
                back = wide_state(fixed)
                assert not back["wide"] and not back["cls"] and not back["centerInert"] and back["text"] == "大きく" and back["room"] == normal3d["room"], \
                    f"［戻る］で元の形に戻らない: {back}"
                assert_room_storage_untouched(fixed, "固定時刻の大きく開く形")
                print(f"  ✓ R135 部屋が窓を埋める（右の列 3D 人の広がり {m3['span']:.0%}・ドット絵 {mp['fx']:.0%}×{mp['fy']:.0%}／大きく開いて"
                      f" ドット絵 {mpw['fx']:.0%}×{mpw['fy']:.0%}・3D {m3w['span']:.0%}・人は全員窓の中）・［大きく］で中央と右の列（左の一覧は残す・"
                      "人の一覧は 3D が横・ドット絵が下・会話の列はそのまま）・Esc・ダブルクリック・［戻る］・固定時刻は形を記憶しない")

                for width, height in VIEWPORTS:
                    fixed.set_viewport_size({"width": width, "height": height})
                    fixed.wait_for_timeout(150)
                    overflow = fixed.evaluate("""() => Math.max(document.documentElement.scrollWidth,
                        document.body.scrollWidth) - innerWidth""")
                    assert overflow <= 0, f"{width}×{height} で横スクロール {overflow}px"
                    if width < 720:
                        fixed.locator("#app-menu").click()
                        assert fixed.locator("#app-search").is_visible(), "小さい画面で左の一覧が開かない"
                        fixed.locator("#app-sidebar-close").click()
                    if width < 1000:
                        fixed.locator("#app-details-toggle").click()
                    computed_design(fixed)
                    if width < 1000:
                        fixed.locator("#app-details-close").click()
                print("  ✓ 1440×900 / 1280×800 / 1024×768 / 390×844 の横スクロール 0・引き出し・計算後の色と角丸")

                fixed.set_viewport_size(VIEWPORT)
                fixed.evaluate("window.__appSmokeCanvas = [...document.querySelectorAll('#app-room > .app-room-layer canvas')].find(c => c.getClientRects().length)")
                fixed.locator("#app-room-pixel").click()
                fixed.wait_for_function("window.__appSmokeCanvas !== [...document.querySelectorAll('#app-room > .app-room-layer canvas')].find(c => c.getClientRects().length)")
                assert_room_storage_untouched(fixed, "固定時刻の切替ボタン")
                fixed.close()

                page = context.new_page()
                configure(page, world, errors, activity_calls)
                # 3D の部屋は SwiftShader（headless）では 1 コマ数秒（実測 rAF 3/s・evaluate 最長 11 秒）＝クリックが待ちで落ちる。
                # live の操作は保存したドット絵＋小窓を畳んだ状態で回す。小窓の 3D は作らない。
                page.add_init_script("try { localStorage.setItem('aioffice.app.room', 'pixel'); localStorage.setItem('aioffice.app.pip', '0'); } catch (e) {}")
                page.goto(url)
                page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
                assert room_mode(page) == "pixel", "保存したドット絵の部屋を読み込まない"
                assert page.locator("#app-room").get_attribute("data-room-pip") == "0", "保存した小窓の畳みを読み込まない"
                assert page.locator("#app-room canvas").count() == 1, "畳んだ小窓の 3D canvas が作られた"
                assert page.locator('#app-room canvas[data-room="3d"]').count() == 0, "畳んだ小窓に 3D が作られた"
                assert page.locator(".app-room-pip-show").is_visible(), "保存で畳んだ小窓を戻すボタンがない"
                print("  ✓ live は保存したドット絵・畳んだ小窓を読み込み、3D canvas を作らない")
                page.locator(f'.app-session-row[data-app-session="{session}"]').first.click()
                page.wait_for_function("""(s) => {
                    const v = window.__office.debug.selected;
                    return (typeof v === 'function' ? v() : v) === s;
                }""", arg=session)
                page.wait_for_selector("#app-activity [data-act-key]", timeout=10000)
                page.wait_for_function("() => (document.querySelector('#app-activity')?.innerText || '').includes('文章が折り返す')", timeout=15000)
                assert "文章が折り返す" in page.locator("#app-activity").inner_text(), "中央の作業ビューが選択した会話でない"
                print("  ✓ 左の一覧から選択すると中央の作業ビューに activity の行が出る")
                # R142-S1-0 ②: 手数の予算（入力欄）＝待ちの無い人を一覧で選んでから入力欄に打ち始めるまでの手（入力欄にフォーカスがあれば 0）
                hands_input = check_hands("input", 0 if page.evaluate(
                    "() => document.activeElement === document.querySelector('#app-input')") else 1)

                # R141: 左の列はプロジェクトの枠（見出しがタブ）。あなたの番の行は上の枠にだけ出る（プロジェクトの枠に二重に並べない）・
                # タブで畳めて端末に覚える・全員があなたの番に移ったプロジェクトはタブ 1 行で、押すとあなたの番のその行へ
                lists = page.evaluate("""() => ({
                    turn: [...document.querySelectorAll('#app-attention-list .app-session-row')].map((r) => r.dataset.appSession),
                    folders: [...document.querySelectorAll('#app-projects .app-session-row')].map((r) => r.dataset.appSession) })""")
                assert lists["turn"], f"前提: あなたの番が空: {lists}"
                dup = sorted(set(lists["turn"]) & set(lists["folders"]))
                assert not dup, f"あなたの番の行がプロジェクトの枠にも並んでいる: {dup}"
                tab = page.locator("#app-projects .app-project-group:not(.is-turn-link) .app-folder-tab").first
                assert tab.get_attribute("aria-expanded") == "true", "枠のタブが開いた状態で始まらない"
                tab.click()
                assert tab.get_attribute("aria-expanded") == "false", "タブを押しても畳まれない"
                body_hidden = page.evaluate("(id) => document.getElementById(id).hidden", tab.get_attribute("aria-controls"))
                assert body_hidden, "畳んだ枠の中身が見えたまま"
                saved = page.evaluate("() => localStorage.getItem('aioffice.app.collapsed')")
                assert saved and saved != "[]", f"畳んだ枠を端末に覚えない: {saved}"
                tab.click()
                assert tab.get_attribute("aria-expanded") == "true", "もう一度押しても開かない"
                link = page.locator("#app-projects .app-project-group.is-turn-link .app-folder-tab").first
                if link.count():
                    want = link.get_attribute("data-turn-session")
                    link.click()
                    got = page.evaluate("() => document.activeElement?.closest('#app-attention-list .app-session-row')?.dataset.appSession || null")
                    assert got == want, f"返答待ちだけのタブを押しても、あなたの番のその行へ移らない（{got} / {want}）"
                print("  ✓ R141 プロジェクトの枠とタブ: あなたの番は二重に並ばない・タブで畳めて覚える・返答待ちだけのタブはあなたの番の行へ")

                # R135: 大きく開く ⇄ 戻す で、入力欄の下書き・選んでいる人・会話と右の列のスクロール位置を失わない。一覧で人を選ぶと
                # その人の会話へ戻る。どちらの形だったかはブラウザごとに覚えて、開き直すと同じ形（壊れた値は通常の形）
                draft = "大きく開いても消えない下書き"
                page.locator("#app-input").fill(draft)
                page.evaluate("() => { document.querySelector('#app-details').scrollTop = 120; }")
                kept = page.evaluate("""() => ({ details: document.querySelector('#app-details').scrollTop,
                    talk: document.querySelector('#app-activity-scroll').scrollTop })""")
                assert kept["details"] > 0, f"前提: 右の列がスクロールできない: {kept}"
                # ［大きく］の押下は上の固定時刻の節が見る。ここはボタンと同じ関数で開く（Playwright の click は押す前にボタンを
                # 見える所までスクロールする＝開く前の右の列の位置を検査の側が 0 へ動かしてしまう）
                page.evaluate("() => window.__office.debug.setRoomWide(true)")
                assert page.evaluate("() => localStorage.getItem('aioffice.app.wide')") == "1", "大きく開いた形を覚えない"
                w = wide_state(page)
                assert w["wide"] and w["centerInert"], f"live で大きく開かない: {w}"
                room_fill(page, "R135 live の大きく開いたドット絵", min_span=0.6, pixel_area=0.95)
                page.keyboard.press("Escape")
                after = page.evaluate("""() => ({ details: document.querySelector('#app-details').scrollTop,
                    talk: document.querySelector('#app-activity-scroll').scrollTop, input: document.querySelector('#app-input').value })""")
                assert not wide_state(page)["wide"] and after["input"] == draft and selected(page) == session, \
                    f"戻すと下書きか選んでいる人が変わった: {after}・選択 {selected(page)}"
                assert after["details"] == kept["details"] and after["talk"] == kept["talk"], f"戻すとスクロール位置が変わった: {kept} → {after}"
                assert page.evaluate("() => localStorage.getItem('aioffice.app.wide')") == "0", "戻した形を覚えない"
                other = next(s for s in sorted(expected_sessions) if s != session)
                page.locator("#app-room-expand").click()
                page.locator(f'#app-people .app-session-row[data-app-session="{other}"]').click()
                assert not wide_state(page)["wide"] and selected(page) == other, "一覧で人を選んでも大きく開いた形のまま／その人にならない"
                page.locator(f'.app-session-row[data-app-session="{session}"]').first.click()
                assert selected(page) == session and page.locator("#app-input").input_value() == draft, "元の人へ戻すと下書きが消えた"
                page.locator("#app-room-expand").click()                       # 大きく開いたまま閉じる → 開き直すと同じ形
                again = context.new_page()
                # 推定のピンだけがある応答。隠れたゲージの描画まで待ち、取得前の初期表示と区別する。
                only_pace = {"providers": [{"id": "claude", "kind": "tokens", "tokens": {"byModel": {}},
                                            "pace": {"pct": 95}}]}
                configure(again, world, errors, activity_calls, status_board=only_pace)
                again.goto(url)
                again.wait_for_function("window.__office && window.__office.ready", timeout=30000)
                again.locator("#gcreditbody .gprov").wait_for(state="attached")
                assert again.locator("#app-usage-rows .app-usage-row").count() == 0
                assert again.locator("#app-usage-empty").is_visible()
                assert again.locator("#app-usage-empty").inner_text() == "まだ取得していません"
                assert again.locator("#app-tool-badge").get_attribute("title") is None
                assert again.evaluate("() => window.__office.debug.roomWide()") and wide_state(again)["cls"], "開き直すと大きく開いた形で開かない"
                again.locator("#app-room-expand").click()
                again.evaluate("() => localStorage.setItem('aioffice.app.wide', 'yes')")
                again.reload()
                again.wait_for_function("window.__office && window.__office.ready", timeout=30000)
                assert not again.evaluate("() => window.__office.debug.roomWide()"), "壊れた値で大きく開いた（既定は通常の形）"
                again.close()
                page.locator("#app-room-expand").click()
                assert not wide_state(page)["wide"], "前提: live の画面を通常の形へ戻せない"
                page.locator("#app-input").fill("")
                print("  ✓ R135 live: 大きく開く ⇄ Esc で下書き・選んでいる人・会話と右の列のスクロール位置が残る・一覧で人を選ぶとその人の会話へ・"
                      "形を覚えて開き直すと同じ形（壊れた値は通常）")

                # R122 レビュー（medium）: 同じデータの再取得で行を作り直さない＝フォーカスと押しかけのクリックを失わない
                page.evaluate("""(s) => {
                    window.__appRow = document.querySelector(`#app-people .app-session-row[data-app-session="${s}"]`);
                    window.__appRow.focus();
                }""", session)
                page.evaluate("w => { window.__office.inject(w); window.__office.inject(w); }", world)
                assert page.evaluate("() => window.__appRow.isConnected && document.activeElement === window.__appRow"), \
                    "同じデータの再描画で一覧の行が作り直され、フォーカスが外れた"
                print("  ✓ 同じデータの再描画で一覧の行を使い回す（フォーカスが残る）")

                # 2026-11-14: 中央の記録も、同じデータなら描き直さない（毎秒の /api/office で丸ごと作り直すと、中央の文を選んでも 1 秒で
                # 外れた＝本番で確かめた）。中身が替わったら描き直す（同じ節を使い回し続けない）。
                page.evaluate("""() => { const n = [...document.querySelectorAll('#app-activity [data-act-key]')]
                    .find((x) => (x.textContent || '').includes('文章が折り返す'));
                  window.__actNode = n; getSelection().selectAllChildren(n); }""")
                chosen = page.evaluate("() => getSelection().toString()")
                page.evaluate("w => { window.__office.inject(w); window.__office.inject(w); }", world)
                kept = page.evaluate("() => ({ alive: window.__actNode.isConnected, sel: getSelection().toString() })")
                assert "文章が折り返す" in chosen and kept["alive"] and kept["sel"] == chosen, \
                    f"同じデータの再描画で中央の記録が作り直され、選んだ文が外れた: {kept}"
                changed = json.loads(json.dumps(world))
                for row in [*changed.get("employees", []), *changed.get("roster", []),
                            *(b for r in changed.get("roster", []) for b in (r.get("sessions") or []))]:
                    if row.get("session") == session:
                        row["state"] = "idle"
                page.evaluate("w => window.__office.inject(w)", changed)
                assert not page.evaluate("() => window.__actNode.isConnected"), "状態が替わっても中央の記録を描き直さない"
                page.evaluate("w => window.__office.inject(w)", world)
                page.evaluate("() => getSelection().removeAllRanges()")
                print("  ✓ 同じデータの再描画で中央の記録を作り直さない（選んだ文が残る）・状態が替われば描き直す")

                message = "アプリ画面からのスモーク用の指示です"
                page.locator("#app-input").fill(message)
                page.locator("#app-input").press("Shift+Enter")
                assert "\n" in page.locator("#app-input").input_value(), "Shift+Enter で改行できない"
                assert not (home / ".claude" / "office_inbox" / f"{session}.json").exists(), "Shift+Enter で送信された"
                page.locator("#app-input").press("Enter")
                inbox = wait_file(home / ".claude" / "office_inbox" / f"{session}.json")
                assert message in json.dumps(inbox, ensure_ascii=False), "inbox に書かれた指示が違う"
                print("  ✓ 入力欄の Shift+Enter は改行・Enter は実 inbox ファイルに投函")

                approvals = home / ".claude" / "office_approvals"
                approvals.mkdir(parents=True, exist_ok=True)
                stop_heartbeat = start_heartbeat(approvals)   # 本物の hook と同じ 1 秒ごとの心拍（負荷で 10 秒を越えても掲示を生かす）

                def asked_world(aid):
                    (approvals / f"{session}.{aid}.json").write_text(json.dumps({
                        "session": session, "askId": aid, "tool": "Bash", "kind": "permission",
                        "title": "npm test", "options": [], "ts": time.time(),
                        "deadline": time.time() + 600, "pid": 1}), encoding="utf-8")
                    asked = json.loads(json.dumps(world))
                    ask_fields = {"attention": True, "approvalMin": 2, "listening": False, "question": "",
                                  "ask": {"tool": "Bash", "kind": "permission", "title": "npm test", "askId": aid}}
                    next(p for p in asked["roster"] if p["session"] == session).update(ask_fields)
                    # departmentBoard は個別 employee を優先する。集約の代表と brief も同じ掲示にそろえる。
                    for employee in asked.get("employees", []):
                        if employee.get("session") == session:
                            employee.update(ask_fields)
                    for project in asked["roster"]:
                        for brief in project.get("sessions", []):
                            if brief.get("session") == session:
                                brief.update(ask_fields)
                    return asked

                ask_id = "c0ffee22" * 4
                asked = asked_world(ask_id)
                page.evaluate("w => window.__office.inject(w)", asked)
                page.wait_for_selector("#app-answer button[data-answer]", timeout=5000)
                hands = Hands()                                 # R142-S1-0 ②: カードが中央に出てから答えが届くまでの手
                hands.click(page.locator("#app-answer button[data-answer]").filter(has_text="許可").first)
                reply = wait_file(approvals / f"{session}.{ask_id}.reply.json")
                assert reply["behavior"] == "allow" and reply["src"] == "local", f"許可の reply が違う: {reply}"
                hands_permission = check_hands("permission", hands.n)
                print("  ✓ 中央の許可カードから実 reply ファイル（allow / local）に回答・"
                      f"手数の予算（骨組み）許可 {hands_permission} 手／入力欄 {hands_input} 手")
                # R142-S1-A1a: 答えたら 0.7 秒で次の番へ・J／K・/・フォーカスの決まり・報告パネルの旗（終わりは session を選び直して返す）
                check_turn_keys(page, context, url, world, approvals, session, errors)
                check_question_keys(browser, url, world, approvals, errors)
                check_multi_question(browser, url, world, approvals, errors)
                check_allow_keys(browser, url, world, approvals, errors)
                check_new_session(browser, world, errors)       # R144-M3-S2a（自分の daemon・偽の CLI・一時 HOME）
                check_term_follow(browser, world, errors)       # R144-M3-S1c（自分の daemon・偽の claude の /clear・一時 HOME）
                check_place(browser, world, errors)             # R144-M3-S2b-1（自分の daemon・場所の札と R2-7 の「閉じた」・一時 HOME）
                check_boss(browser, errors)                     # R143-S2a（自分の daemon・合成のタイムラインと会話ファイル・一時 HOME）

                # R122 レビュー（high）: 下書きは書き始めた時点の要求に縛る（R100-0）。書いている間に要求が A→B に替わったら
                # 送らずに知らせ、いまの要求を見せた後の 2 回目だけが B へ届く（A への文章が黙って B の答えにならない）。
                first, second = "a1b2c3d4" * 4, "d4c3b2a1" * 4
                # 画面は 3 秒ごとに /api/office を取り直す。固定の world を返したままだと、注入した掲示がその窓で消え、
                # 2 回目の送信が掲示への答えにならない（前からある揺れ・R142-S1-A1b の節の所要で当たった）＝この節の間は注入と同じ world を返す
                draft_world = {"w": asked_world(first)}
                serve_draft = lambda route: route.fulfill(json=draft_world["w"])  # noqa: E731
                page.route("**/api/office*", serve_draft)
                page.evaluate("w => window.__office.inject(w)", draft_world["w"])
                draft = "要求 A への返事として書いた文章"
                page.locator("#app-input").fill(draft)
                draft_world["w"] = asked_world(second)
                page.evaluate("w => window.__office.inject(w)", draft_world["w"])
                page.locator("#app-input").press("Enter")
                page.wait_for_function("() => (document.querySelector('#toast')?.innerText || '').includes('表示の後で要求が替わりました')",
                                       timeout=5000)
                time.sleep(1.0)
                assert not (approvals / f"{session}.{first}.reply.json").exists(), "替わる前の要求 A へ答えた"
                assert not (approvals / f"{session}.{second}.reply.json").exists(), "A への下書きが黙って B へ届いた"
                assert page.locator("#app-input").input_value() == draft, "止めた下書きが消えた"
                page.locator("#app-input").press("Enter")
                reply = wait_file(approvals / f"{session}.{second}.reply.json")
                assert reply["behavior"] == "deny" and reply.get("message") == draft, f"2 回目の送信が B に届かない: {reply}"
                print("  ✓ 下書きの途中で要求が替わると送らずに知らせ、2 回目だけがいまの要求へ届く")
                page.unroute("**/api/office*", serve_draft)

                # R123-B: 質問はサーバーが「（選択肢 / …）」を連結して運ぶ。会話の末尾に同じ質問が選択肢つきで見えているときは、
                # 答えのカードは種類と待ち時間とボタンだけ（題を繰り返さない）・(Recommended) は札・一覧の行にも連結を出さない
                q_session = next(p["session"] for p in roster if p.get("question") and p.get("questionOptions"))
                # 違いは 31 字目より後ろ（旧実装は先頭 30 字だけで同じと見なしていた）
                q_text = "この設計で確定していいですか？いまの案のまま進めます。設定は検証環境のものを使います。"
                q_opts = [{"label": "案A で進める (Recommended)", "description": ""}, {"label": "案B", "description": ""},
                          {"label": "自分で書く", "description": ""}]
                ACTIVITY_BY_SESSION[q_session] = ACTIVITY + [
                    {"k": "q", "t": q_text, "o": [o["label"] for o in q_opts], "ts": 1753799830}]
                q_world = json.loads(json.dumps(world))
                for row in [*q_world["roster"], *q_world.get("employees", [])]:
                    if row.get("session") == q_session:
                        row.update({"question": q_text + "（" + " / ".join(o["label"] for o in q_opts) + "）",
                                    "questionOptions": q_opts, "attention": True})
                page.evaluate("w => window.__office.inject(w)", q_world)
                page.locator(f'#app-attention-list .app-session-row[data-app-session="{q_session}"]').first.click()
                page.wait_for_selector("#app-answer.is-follow", timeout=15000)
                kind = page.locator("#app-answer .app-question-kind").inner_text()
                assert kind.startswith("質問") and q_text not in kind, f"会話に見えている質問をカードが繰り返した: {kind!r}"
                labels = page.locator("#app-answer button[data-answer]").all_inner_texts()
                assert not any("Recommended" in t for t in labels), f"(Recommended) が文のまま出た: {labels}"
                assert page.locator("#app-answer button[data-answer] .app-rec").count() == 1, "おすすめの札が無い"
                row_line = page.locator(f'.app-session-row[data-app-session="{q_session}"] .app-row-line').first.inner_text()
                assert "（案A" not in row_line and q_text in row_line, f"一覧の行に選択肢の連結が出た: {row_line!r}"
                # 別モデルレビュー（medium）: 状態が会話より先に替わり、先頭が同じで末尾だけ違う新しい質問が来たら、題を省かない
                # （古い質問を見ながら新しい要求に答えさせない）。会話の行は古い質問のまま
                q_new = q_text.replace("検証環境", "本番環境")
                for row in [*q_world["roster"], *q_world.get("employees", [])]:
                    if row.get("session") == q_session:
                        row["question"] = q_new + "（" + " / ".join(o["label"] for o in q_opts) + "）"
                page.evaluate("w => window.__office.inject(w)", q_world)
                page.wait_for_function("(t) => { const a = document.querySelector('#app-answer'); return a && !a.classList.contains('is-follow') && a.innerText.includes(t); }",
                                       arg=q_new, timeout=10000)
                print("  ✓ 会話の末尾と同じ質問はカードで繰り返さない・おすすめは札・一覧の行に選択肢の連結を出さない・末尾だけ違う新しい質問は題を出す")

                # R127: 出勤の口の Bot の相談に Mac から答える。本物の口（この一時 home）に Bot を登録して相談を出し、本物の daemon が
                # 作った行（employees・roster）を画面へ流す → 「あなたの番」→ 答えのカード → 選択肢 → 本物の /api/approval/reply の
                # bot- の枝 → 口の inbox に答えと choice。掲示板（office_approvals）には何も書かれない（Bot は許可を持たない＝不変条件 7）。
                # Bot が書いた文（名前・問い・選択肢）は文字として描く（HTML の要素にならない＝手元の画面から何も動かせない）。
                if str(ROOT / "server") not in sys.path:
                    sys.path.insert(0, str(ROOT / "server"))
                import office_door
                bot_name = "<b>郵便受け</b>"
                poison = '<img src=x onerror="window.__r127_pwned=1">'
                assert office_door.add_bot("mailbox", bot_name, "受信箱", home=home)["ok"]
                assert office_door.checkin("mailbox", "依頼を読みました", home=home)["ok"]
                asked_bot = office_door.ask("mailbox", "請求書を送ってよい？" + poison, ["送る<i>今</i>", "明日にする"], home=home)
                assert asked_bot["ok"], asked_bot
                bot_session = "bot-mailbox"
                live = None
                for _ in range(40):                                  # daemon の走査（キャッシュ 2 秒）に Bot の行が出るまで
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/office", headers={"X-Office-Local": "1"})
                    live = json.loads(urllib.request.urlopen(req, timeout=5).read())
                    if any(e.get("session") == bot_session and e.get("ask") for e in live.get("employees", [])):
                        break
                    time.sleep(0.25)
                bot_emps = [e for e in live.get("employees", []) if e.get("session") == bot_session]
                bot_roster = [r for r in live.get("roster", []) if r.get("session") == bot_session]
                assert bot_emps and bot_roster and bot_emps[0].get("vendor") == "bot" \
                    and bot_emps[0]["ask"]["askId"] == asked_bot["askId"], f"daemon の office に Bot の相談の行が無い: {bot_emps}"
                bot_world = json.loads(json.dumps(world))
                bot_world["employees"] = [*bot_world.get("employees", []), *bot_emps]
                bot_world["roster"] = [*bot_world["roster"], *bot_roster]
                # 画面は /api/office を取り直す（SSE の間は 15 秒ごと）＝固定の world を返したままだと、注入した Bot の行がその窓で消え、
                # 続く一覧の Bot の行の押下が 30 秒待って落ちた（2026-11-21・R142-S1-A2 の回で 1 回踏んだ）＝この節の間は注入と同じ world を返す
                bot_view = {"w": bot_world}
                serve_bot = lambda route: route.fulfill(json=bot_view["w"])  # noqa: E731
                page.route("**/api/office*", serve_bot)
                page.evaluate("w => window.__office.inject(w)", bot_world)
                bot_row = page.locator(f'#app-attention-list .app-session-row[data-app-session="{bot_session}"]')
                bot_row.first.wait_for(timeout=10000)
                bot_row.first.click()
                page.wait_for_function("""() => [...document.querySelectorAll('#app-answer button[data-answer]')]
                    .some(b => (b.innerText || '').includes('明日にする'))""", timeout=10000)
                drawn = page.evaluate("""() => ({ imgs: document.querySelectorAll('#app-answer img, #app-attention-list img, #app-people img, .app-main-head img').length,
                    tags: document.querySelectorAll('#app-answer b, #app-answer i, #app-attention-list b, #app-attention-list i').length,
                    pwned: window.__r127_pwned === 1, card: document.querySelector('#app-answer').innerText,
                    row: document.querySelector('#app-attention-list .app-session-row[data-app-session="bot-mailbox"]').innerText })""")
                assert drawn["imgs"] == 0 and drawn["tags"] == 0 and not drawn["pwned"], f"Bot の文が HTML として描かれた: {drawn}"
                assert "<i>今</i>" in drawn["card"] and bot_name in drawn["row"], f"Bot の文が文字のまま見えていない: {drawn}"
                allow_like = [t for t in page.locator("#app-answer button[data-answer]").all_inner_texts() if "許可" in t]
                assert not allow_like, f"Bot の相談のカードに許可のボタンがある: {allow_like}"
                # 押している間に次のデータが来ても答えが消えない（2026-11-14 本番で見つけた: 中央はデータのたびに作り直す＝押した
                # ボタンが離す前に外れるとブラウザはクリックを出さない → ui/hud/press_hold.js が押している間の描き直しを離した後へ回す）。
                # 人の押し方＝押す → （データが来る）→ 同じボタンのまま → 離す → 答えが届く。離した後は描き直しが走る（ためた 1 回）
                # 選んだ直後は Bot の記録の読み込みが後から届いて中央を 1 回描き直す（押す前の話＝この検査の対象外）。中央が 0.8 秒動かなくなってから押す
                page.evaluate("""() => { window.__actQuiet = performance.now(); new MutationObserver(() => { window.__actQuiet = performance.now(); })
                    .observe(document.querySelector('#app-activity'), { childList: true, subtree: true }); }""")
                page.wait_for_function("() => performance.now() - window.__actQuiet > 800", timeout=15000)
                target = page.locator("#app-answer button[data-answer]").filter(has_text="明日にする").first
                box = target.bounding_box()
                # 掴むのは「押した瞬間に指の下にあったボタン」（押す前に掴むと、掴んでから押すまでの描き直しで古い要素を見てしまう＝検査の揺れ）
                page.evaluate("""() => { window.__pressed = null; window.addEventListener('pointerdown', (e) => {
                    window.__pressed = e.target.closest('#app-answer button[data-answer]'); }, { capture: true, once: true }); }""")
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                page.mouse.down()
                assert page.evaluate("() => (window.__pressed?.innerText || '').includes('明日にする')"), "押した所に「明日にする」のボタンが無い"
                page.evaluate("w => window.__office.inject(w)", bot_world)
                held = page.evaluate("() => window.__pressed.isConnected")
                page.mouse.up()
                assert held, "押している間に次のデータで中央が作り直され、押したボタンが外れた（離しても答えが届かない）"
                page.wait_for_function("() => !window.__pressed.isConnected", timeout=5000)   # ためた描き直しは離した後に走る
                got = None
                for _ in range(40):
                    got = office_door.inbox("mailbox", home=home)
                    if any(it.get("kind") == "answer" for it in got.get("items", [])):
                        break
                    time.sleep(0.15)
                answers = [it for it in got.get("items", []) if it.get("kind") == "answer"]
                assert len(answers) == 1 and answers[0].get("askId") == asked_bot["askId"] \
                    and (answers[0].get("choice") or {}).get("label") == "明日にする" and answers[0]["choice"]["index"] == 1, \
                    f"Bot の inbox に答え（choice つき）が届いていない: {got}"
                assert not list(approvals.glob("bot-*")), "Bot の相談・答えが承認の掲示板に置かれた（不変条件 7）"
                print("  ✓ R127 Bot の相談: Mac の答えのカード → 選択肢 → 口の inbox に答えと choice・掲示板は使わない・Bot の文は文字として描く")
                print("  ✓ 押している間に次のデータが来ても押したボタンは外れず、離すと答えが届く・ためた描き直しは離した後に走る")

                # R128 #3: Bot を選ぶと中央にその記録（本物の daemon の GET /api/session/activity の bot- の枝＝口の記録）が出る。
                # 誰が（Bot の 1 行・人の吹き出し）・いつ（日付つきの時刻）・何を（出勤・相談と選択肢・答えの札と選んだ番号）。
                # 選択肢の無い相談にセッション向けの 3 本を出さない・「ターミナルを前へ」を出さない・Bot の文は文字のまま。
                def live_bot_world():
                    for _ in range(40):
                        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/office", headers={"X-Office-Local": "1"})
                        live = json.loads(urllib.request.urlopen(req, timeout=5).read())
                        rows = [e for e in live.get("employees", []) if e.get("session") == bot_session]
                        if rows:
                            break
                        time.sleep(0.25)
                    w = json.loads(json.dumps(world))
                    w["employees"] = [*w.get("employees", []), *rows]
                    w["roster"] = [*w["roster"], *[r for r in live.get("roster", []) if r.get("session") == bot_session]]
                    return w, rows[0]

                def wait_bot(pred, what, timeout=20.0):
                    """daemon の走査（SWR・キャッシュ 2 秒）が口のファイルの変化を拾うまで、取り直しては画面へ流す。"""
                    end = time.monotonic() + timeout
                    while True:
                        w, row = live_bot_world()
                        if pred(row):
                            bot_view["w"] = w
                            page.evaluate("w => window.__office.inject(w)", w)
                            return row
                        assert time.monotonic() < end, f"/api/office に {what} が出ない: {row}"
                        time.sleep(0.25)

                wait_bot(lambda r: not r.get("ask"), "答えた後の Bot の行")
                # R142-S1-A1a: 答えると 0.7 秒で次のあなたの番へ進む（Bot の相談も同じ）＝記録を見るために一覧から Bot へ戻る
                page.wait_for_function("(s) => window.__office.debug.selected() !== s", arg=bot_session, timeout=10000)
                page.locator(f'#app-people .app-session-row[data-app-session="{bot_session}"]').click()
                page.wait_for_function("(s) => window.__office.debug.selected() === s", arg=bot_session, timeout=10000)
                page.wait_for_function("""() => [...document.querySelectorAll('#app-activity .act-said')]
                    .some(n => n.textContent === '相談への答え（選択肢 2）')""", timeout=15000)
                rec = page.evaluate("""() => { const a = document.querySelector('#app-activity');
                    return { events: [...a.querySelectorAll('.act-event')].map(n => n.textContent),
                             q: [...a.querySelectorAll('.act-question')].map(n => n.getAttribute('data-qtext')),
                             opts: [...a.querySelectorAll('.act-question .act-option-label')].map(n => n.textContent),
                             said: [...a.querySelectorAll('.act-said')].map(n => n.textContent),
                             times: [...a.querySelectorAll('.act-time')].map(n => n.textContent),
                             imgs: a.querySelectorAll('img, b, i').length, live: a.querySelectorAll('.act-live').length,
                             pwned: window.__r127_pwned === 1,
                             jump: document.querySelector('#app-jump').hidden,
                             delivery: document.querySelector('#app-delivery').textContent,
                             term: document.querySelector('#app-terminal-toggle').hidden }; }""")
                assert rec["events"] and rec["events"][0].startswith("出勤") and "依頼を読みました" in rec["events"][0], \
                    f"中央に Bot の出勤が出ない: {rec}"
                assert rec["q"] == ["請求書を送ってよい？" + poison] and rec["opts"] == ["送る<i>今</i>", "明日にする"], \
                    f"中央に Bot の相談と選択肢が文字のまま出ない: {rec}"
                assert rec["said"] == ["相談への答え（選択肢 2）"], f"答えの札（選んだ選択肢の番号）が出ない: {rec}"
                assert rec["times"] and "/" in rec["times"][0], f"記録の最初の行に日付つきの時刻が無い: {rec}"
                assert rec["imgs"] == 0 and not rec["pwned"] and rec["live"] == 0, f"Bot の文が HTML になった／考え中を出した: {rec}"
                assert rec["jump"] and rec["term"], f"Bot に「ターミナルを前へ」／ターミナルの切替を出した: {rec}"
                assert rec["delivery"] == "Bot が次に出勤したときに読みます", f"Bot への届き方の案内が違う: {rec}"
                print("  ✓ R128 Bot の記録: 中央に出勤・相談と選択肢・答えの札（選択肢 2）・日付つきの時刻・Bot の文は文字のまま・ターミナルへの移動なし")

                # 選択肢の無い相談: セッション向けの 3 本（承認して進める・いったん停止・進捗を報告）を出さない＝自由な文だけ
                asked2 = office_door.ask("mailbox", "棚の件はどうする？", home=home)
                assert asked2["ok"], asked2
                wait_bot(lambda r: (r.get("ask") or {}).get("askId") == asked2["askId"], "2 つ目の相談")
                page.wait_for_function("() => document.querySelectorAll('#app-answer button[data-answer]').length > 0", timeout=15000)
                labels = page.locator("#app-answer button[data-answer]").all_inner_texts()
                assert labels == ["自由に書く"], f"選択肢の無い Bot の相談にセッション向けの定型が出た: {labels}"
                assert page.locator("#app-input").get_attribute("placeholder") == "相談への答えを書く…"
                page.locator("#app-input").fill("棚は来週にしてください")
                page.locator("#app-input").press("Enter")
                got = None
                for _ in range(60):
                    got = office_door.inbox("mailbox", home=home)
                    if any(it.get("kind") == "answer" and it.get("askId") == asked2["askId"] for it in got.get("items", [])):
                        break
                    time.sleep(0.15)
                free = [it for it in got.get("items", []) if it.get("askId") == asked2["askId"]]
                assert free and free[0]["text"] == "棚は来週にしてください" and "choice" not in free[0], f"自由な文の答えが届かない: {got}"
                wait_bot(lambda r: not r.get("ask"), "2 つ目の相談が閉じた Bot の行")
                page.wait_for_function("""() => [...document.querySelectorAll('#app-activity .act-said')]
                    .map(n => n.textContent).join('|') === '相談への答え（選択肢 2）|相談への答え'""", timeout=15000)
                # 相談が閉じた後の言葉は指示（/api/instruct）＝記録に「指示」の札（未読がある Bot でも送れたら取り直す）
                page.locator("#app-input").fill("棚も見て")
                page.locator("#app-input").press("Enter")
                page.wait_for_function("""() => [...document.querySelectorAll('#app-activity .act-user')]
                    .some(n => n.textContent.includes('棚も見て') && n.textContent.includes('指示'))""", timeout=15000)
                assert any(it.get("kind") == "instruct" and it.get("text") == "棚も見て"
                           for it in office_door.inbox("mailbox", home=home)["items"]), "Mac の指示が Bot の inbox に無い"
                assert not list(approvals.glob("bot-*")), "Bot の答え・指示が承認の掲示板に置かれた（不変条件 7）"
                print("  ✓ R128 選択肢の無い Bot の相談は自由な文だけ（3 本を出さない）→ 答えの札・相談が閉じた後の言葉は「指示」の札")

                assert office_door.remove_bot("mailbox", home=home)["ok"]
                page.unroute("**/api/office*", serve_bot)
                page.evaluate("w => window.__office.inject(w)", world)
                check_bot_panel(page, home, port, world, errors)
                check_today_card(page)

                assert page.locator("#app-room canvas").count() == 1, "live の操作中に畳んだ小窓の canvas が増えた"
                page.evaluate("window.__appSmokeCanvas = [...document.querySelectorAll('#app-room > .app-room-layer canvas')].find(c => c.getClientRects().length)")
                page.locator("#app-room-3d").click(timeout=60000)
                page.wait_for_function("() => localStorage.getItem('aioffice.app.room') === '3d'", timeout=60000)
                page.wait_for_function("window.__appSmokeCanvas !== [...document.querySelectorAll('#app-room > .app-room-layer canvas')].find(c => c.getClientRects().length)",
                                       timeout=60000)
                assert room_mode(page) == "3d", "3D の部屋へ切り替わらない"
                page.locator("#app-room-pixel").click(timeout=60000)
                page.wait_for_function("() => localStorage.getItem('aioffice.app.room') === 'pixel'", timeout=60000)
                assert room_mode(page) == "pixel", "ドット絵の部屋へ戻らない"
                print("  ✓ 保存したドット絵の部屋を読み込み・3D へ canvas を交換して保存・ドット絵へ戻して保存")
                for suffix, label in (("&t=3.2", "固定時刻"), ("&demo=1", "デモ")):
                    protected_page = context.new_page()
                    # デモも静止させて SwiftShader の連続描画による操作待ちを避ける。
                    protected_page.emulate_media(reduced_motion="reduce")
                    protected_calls = []
                    configure(protected_page, world, errors, protected_calls)
                    guard_room_storage(protected_page)
                    protected_page.goto(url + suffix)
                    protected_page.wait_for_function("window.__office && window.__office.ready", timeout=30000)
                    assert room_mode(protected_page) == "3d", f"{label}で保存済みの部屋を読み込んだ"
                    assert protected_page.locator(".app-room-pip").is_visible(), f"{label}で保存済みの小窓の畳みを読み込んだ"
                    protected_page.locator(".app-room-pip-swap").click()
                    assert room_mode(protected_page) == "pixel", f"{label}でドット絵へ切り替わらない"
                    protected_page.locator(".app-room-pip-hide").click()
                    protected_page.locator(".app-room-pip-show").click()
                    protected_page.locator("#app-room-3d").click()
                    assert_room_storage_untouched(protected_page, label)
                    assert not protected_calls, f"{label}で activity を取得した"
                    if label == "デモ":
                        assert protected_page.locator("#app-today").is_hidden(), "デモに「今日の 1 枚」が出た（デモには記録が無い）"
                    protected_page.close()
                print("  ✓ 固定時刻とデモは部屋・小窓の保存を読み書きしない・切替/交換/隠す/戻す・activity の取得 0")
                stop_heartbeat()
                browser.close()
            assert not errors, "ブラウザのエラー: " + " | ".join(errors[:8])
            print("  ✓ console.error / pageerror 0")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
    return 0


def main_allow_keys():
    """`--only-allow-keys`: R142-S1-A2 の節だけを回す（守りの変異を 1 つずつ当てて赤を確かめる検査用・本物の daemon・一時 home・心拍つき）。
    verify は使わない（verify は全部を回す main）。"""
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    errors = []
    TMP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="app-smoke-a2-", dir=TMP) as temp:
        home = pathlib.Path(temp)
        port = free_port()
        proc = start_server(port, home)
        approvals = home / ".claude" / "office_approvals"
        approvals.mkdir(parents=True, exist_ok=True)
        stop_heartbeat = start_heartbeat(approvals)
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=SWIFTSHADER)
                check_allow_keys(browser, f"http://127.0.0.1:{port}/?ui=app&seed=11", world, approvals, errors)
                browser.close()
        finally:
            stop_heartbeat()
            proc.terminate()
            proc.wait(timeout=5)
    assert not errors, "ブラウザのエラー: " + " | ".join(errors[:8])
    print("  ✓ console.error / pageerror 0")
    return 0


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        raise SystemExit(main_allow_keys() if "--only-allow-keys" in args else main_new_session() if "--only-new-session" in args
                         else main_boss() if "--only-boss" in args else main_term_follow() if "--only-term-follow" in args
                         else main_place() if "--only-place" in args else main())
    except (AssertionError, RuntimeError) as exc:
        print(f"  ✗ app スモーク: {exc}")
        raise SystemExit(1)
