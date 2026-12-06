#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R99 Phase 2: コックピットの**本物の端末**をブラウザから打つ E2E。

「端末が開いた」ではなく、**キーボードで打った文字が本物の pty に届き、出力が画面に返る**
ところまで確かめる。ここが壊れると、コックピットの芯（オフィスと端末が同じ画面にある）が消える。

検査:
  1. ＋ 端末 → シェルを開く → タブが増え、中央に xterm が出る（会話ビューは畳まれる）
  2. キーボードで打った `echo SMOKE_$((6*7))` の**出力** SMOKE_42 が画面に出る
     （打った行のエコーでは合わない形の印＝実行を待たずに合格しない）
  2b. **2 回目以降の打鍵も届く**（入力の Promise の鎖が循環して死ぬ実バグを踏んだ）
  3. **Ctrl+C が効く**（sleep 30 を止めて、次のコマンドがすぐ走る）
  4. 窓の大きさを変えると、サーバー側の端末の cols/rows も変わる
  5. **再読み込みしても端末は生きていて、前の出力が戻る**（backlog の再生）
  5b. **再描画で入力欄のフォーカスを端末へ奪わない**（奪うと指示の打鍵が本物のシェルで実行される）
  5c. 購読するのは見えている端末 1 本だけ（HTTP/1.1 の接続 6 本を食い潰さない）
  5c'. タブを往復しても画面モードと中身が残る（続きから読む＝reset しない）
  5d. 一覧から消えた端末は画面からも捨てる
  6. 閉じる → 一覧から消える（プロセスごと止まる）
  6b. デモ（?demo=1）では本物の端末に触らない
  7. console.error / pageerror = 0（全体を通して・最後に見る）
  R111-B4 ペイン（本物の pty・1920×1080＝左右に 40 桁×2 が入る形。サーバーとブラウザは上と同じ 1 本ずつ）:
  8. ＋シェル（1 ペイン）→ ⌘\（xterm の中で）→ ＋シェルが新しい葉に入る（葉 2・見出し 2・subs が別の 2 本・streams 1）
  9. 各ペインの xterm を押して別の印を打つ → 各 termText(id) に自分の印だけ（相手の印もその打鍵のエコーも無い）
  10. /api/term/list の cols は両方とも 1 ペインの時より小さく、rows は両方揃って 1 ペインより見出しの丈のぶんだけ少ない
      （resize が葉ごとに届いている・サーバーの値がブラウザの xterm の桁と一致するまで待つ）
  11. 再読み込み → 木と端末 id が戻る（daemon は生きている・streams 1）・見出しの ✕ で 1 枚に戻り subs 1（端末は止めない）・
      一覧に無い端末 id を保存に混ぜて開くとその葉は空（その id を購読しに行かない）
  12. 接続の実測（多重化が効いている証明）: 4 本のシェルを 2×2 に置き（MAX_TERMS）、/api/term/list を 4 本ずつ並べて 20 回・
      打鍵の往復（echo MARK_i → 出力が termText に届く）を 10 回。Resource Timing の requestStart − fetchStart（待ち行列）
      p95 < 300ms・往復 p95 < 600ms。負荷が高い（1 分の load average ＞ CPU 数）ときだけ閾値を 2 倍まで許して ⚠ を出す
      （嘘の赤も嘘の緑も出さない＝実測値は毎回表示する）。同じ窓の間、ブラウザの Network（CDP）で数えた長い接続の同時の
      最大が端末 1 本・/api/events と合わせて 2 本以下で、サーバーの viewers が端末ごとに 1 人（probe の streams()==1 だけでは
      「ペインごとに 1 本ずつ繋いで active を束ねた」形を見分けられない＝変異で確かめた）
  R144-M3-S1c 端末の会話が替わっても葉の宛先は替えない（本人の裁定 2026-11-27「宛先は本人が替える」・自分の daemon・一時 HOME・
  偽の claude＝tests/_fake_agents_cli.py の /clear と /resume <sid>）:
  13. 一覧に居る会話の葉（sel＝会話の sid）が端末を出している → 端末で /clear → サーバーの /api/term/list の session が新しい会話へ
      （linkState ok・pid は載らない）→ 葉の sel・選びは古い会話のまま・端末は出たまま・足元に「この端末は新しい会話に移りました［切り替える］」
      → 押すと本人の選び（新しい会話は台帳に無い＝term:<id>）→ 台帳に現れたらその会話へ（端末は同じ）
  14. 分けたペイン: 選んでいない葉の端末を /clear → その葉の sel はそのまま・見出しに 1 行と［切り替える］・選んでいる空の葉はそのまま
      → 見出しの［切り替える］で その葉が term:<id> へ → もう一度 /clear → 選んでいる葉で新しい会話を選ぶと、鍵で同じ端末を出していた葉は
      結びが外れる（1 端末 1 ペイン＝同じ xterm を 2 つのペインへ移さない）
  15. 1 枚の葉: 端末がまだ見せている会話が台帳から先に消えた → 葉は term:<id>（台帳の先頭で埋めない）・その会話の指示シートは閉じて知らせる
      → /clear の新しい会話が台帳に現れたらその会話へ
  16. 指示シートを開いたまま端末の会話が台帳の会話へ替わる（/resume）→ シートの宛先も葉の sel も古い会話のまま →［切り替える］で
      本人の select の道（書きかけがあれば閉じて知らせる・無ければシートを新しい会話へ向け直す）
  17. 同じ会話を 2 本の端末が見せる（/resume）→ 葉は見ていた端末のまま（sid の先頭一致で先に開いた端末へ移らない）→ 見ていた端末が
      離れても（/clear）葉は見ていた端末のまま →［切り替える］で同じ会話を見せる端末が 2 本でも見ていた端末に結ぶ

使い方: python3 tests/cockpit_term_smoke.py   （verify.sh ▶7 から呼ぶ・Playwright 必要）
        python3 tests/cockpit_term_smoke.py --only-session-follow   （13〜17 だけ＝守りの変異を当てて赤を確かめる検査用）
"""
import base64
import hashlib
import json
import math
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
from ui_shot import SWIFTSHADER, free_port, start_server  # noqa: E402
from _fake_agents_cli import make_fake_claude, roster_with  # noqa: E402

WORLD = ROOT / "tests" / "fixtures" / "world" / "basic.json"
VIEW = {"width": 1440, "height": 900}
WIDE = {"width": 1920, "height": 1080}       # R111: 端末の列 ≈ 800px＝左右に 40 桁×2 が入る（1440×900 は入らない）
PANES_KEY = "aioffice.cockpit.panes"
DEAD_TERM = "deadbeefdeadbeef"                # 一覧に無い端末 id（保存に混ぜる）
WAIT_P95_MS = 300                             # 12: 要求の待ち行列（requestStart − fetchStart）の p95
ROUND_P95_MS = 600                            # 12: 打鍵の往復の p95
LIST_BATCH, LIST_ROUNDS = 4, 5                # 12: /api/term/list を 4 本ずつ並べて 5 回＝20 回
ROUND_TRIPS = 10


def p95(xs):
    """最近傍順位の 95 パーセンタイル（20 個なら大きい方から 2 番目・10 個なら最大）"""
    s = sorted(xs)
    return s[max(0, math.ceil(0.95 * len(s)) - 1)] if s else float("nan")


# 12: 打鍵の往復の時計（Enter を押す直前に起こし、出力の印が xterm のバッファに届いた時刻を控える）
START_ROUND_TRIP = r"""([id, needle]) => {
  window.__r111rt = null;
  const t0 = performance.now();
  const tick = () => {
    if (window.__office.debug.termText(id).includes(needle)) { window.__r111rt = performance.now() - t0; return; }
    if (performance.now() - t0 > 8000) { window.__r111rt = -1; return; }
    setTimeout(tick, 4);
  };
  tick();
}"""
# 12: /api/term/list を n 本ずつ並べて投げる（印の付いた URL＝ページ自身のポーリングと混ぜない）
LIST_BURST = r"""async ([n, r]) => {
  await Promise.all(Array.from({ length: n }, (_, i) =>
    fetch(`/api/term/list?r111=${r}-${i}`, { headers: { 'X-Office-Local': '1' } }).then((x) => x.json())));
}"""
LIST_TIMINGS = r"""() => performance.getEntriesByType('resource')
  .filter((e) => e.name.includes('/api/term/list?r111='))
  .map((e) => ({ wait: e.requestStart - e.fetchStart, total: e.responseEnd - e.startTime, rs: e.requestStart }))"""
# 11: 葉の body の種類（DOM）
PANE_BODY = r"""id => document.querySelector(`#cp-xterm > .cppane[data-pane="${id}"] > .cppane-body`)?.className || ''"""
VISIBLE_HEADS = r"""() => document.querySelectorAll('#cp-xterm > .cppane:not([hidden]) > .cppane-head').length"""


def show_terminal(page):
    """R121: 単葉の既定は作業。端末を打つ検査は本人の切替を明示してから進める。"""
    page.wait_for_function("""() => document.querySelector('#cp-term').classList.contains('live')
      || !document.querySelector('#cp-activity-toggle').hidden""", timeout=8000)
    if not page.evaluate("() => document.querySelector('#cp-term').classList.contains('live')"):
        page.click("#cp-activity-toggle")


def panes_section(page, check, terms, boot):
    """R111-B4 の節 8〜12（本物の pty のペイン）。上の節のサーバー・ブラウザ・ページをそのまま使う（新しいサーバーを立てない）"""
    d = "window.__office.debug"

    def js_wait(expr, arg=None, timeout=8000):
        try:
            page.wait_for_function(expr, arg=arg, timeout=timeout)
            return True
        except Exception:  # noqa: BLE001 — 待ちの失敗は検査の赤にする
            return False

    def panes():
        return page.evaluate(f"() => {d}.panes()")

    def alive_ids():
        return [t["id"] for t in terms(page) if t["alive"]]

    def text(tid):
        return page.evaluate(f"id => {d}.termText(id)", tid)

    def wait_shown(tid, timeout=8000):
        return js_wait("""id => { const e = document.querySelector(`#cp-xterm > .cppane .cpxt[data-term="${id}"]:not([hidden])`);
            return !!e && !!e.querySelector('.xterm-rows') && !!window.__office.debug.termDims(id); }""", tid, timeout)

    def wait_count(n, timeout=5000):
        return js_wait(f"n => {d}.panes().count === n", n, timeout)

    def wait_subs(n, timeout=5000):
        return js_wait(f"n => {d}.panes().subs.length === n && {d}.panes().streams === 1", n, timeout)

    def open_shell():
        """＋ 端末 → シェル（選んでいる葉に入る）。新しい端末の id（出来なければ None）"""
        before = set(alive_ids())
        page.click("#cp-term-new")
        page.click("#cp-new-shell")
        end = time.monotonic() + 8
        while time.monotonic() < end:
            new = [i for i in alive_ids() if i not in before]
            if new:
                show_terminal(page)
                return new[0] if wait_shown(new[0]) else None
            page.wait_for_timeout(100)
        return None

    def settled(tid, timeout=4.0):
        """サーバーの cols/rows がブラウザの xterm の桁・行と一致するまで待つ（resize が届いた）。一致した (cols, rows)"""
        end = time.monotonic() + timeout
        while True:
            got = page.evaluate("""async (id) => {
                const r = await fetch('/api/term/list', { headers: { 'X-Office-Local': '1' } });
                const t = (await r.json()).terms.find((x) => x.id === id);
                const dm = window.__office.debug.termDims(id);
                return t && dm && t.cols === dm.cols && t.rows === dm.rows ? [t.cols, t.rows, dm.fontSize] : null; }""", tid)
            if got or time.monotonic() > end:
                return got
            page.wait_for_timeout(150)

    # 長い接続（/api/events と /api/term/stream*）の同時の本数を数える（12 の窓の中の最大＝多重化なら端末は 1 本）。
    # ブラウザの Network（CDP）で数える。張り直しで止めた fetch は loadingFailed（net::ERR_ABORTED）が来るが、再読み込みで
    # 捨てた前の文書の要求には来ない（実測: Playwright の requestfailed も CDP も前の文書の 3 本を幽霊として残した・
    # サーバーの viewers は各 1）＝新しい文書（type=Document の要求）が来たら前の文書（loaderId 違い）の要求は数えから外す
    inflight = {}                     # requestId → (種類, loaderId)
    peak = {"on": False, "streams": 0, "long": 0, "opened": 0}
    cdp = page.context.new_cdp_session(page)

    def on_req(ev):
        if ev.get("type") == "Document":
            for rid in [r for r, (_, lid) in inflight.items() if lid != ev.get("loaderId")]:
                inflight.pop(rid, None)
            return
        url = (ev.get("request") or {}).get("url", "")
        kind = "streams" if "/api/term/stream" in url else "events" if "/api/events" in url else None
        if not kind or ev.get("redirectResponse"):
            return
        inflight[ev["requestId"]] = (kind, ev.get("loaderId"))
        if peak["on"]:
            peak["opened"] += kind == "streams"
            peak["streams"] = max(peak["streams"], sum(1 for k, _ in inflight.values() if k == "streams"))
            peak["long"] = max(peak["long"], len(inflight))

    def on_done(ev):
        inflight.pop(ev.get("requestId"), None)

    cdp.on("Network.requestWillBeSent", on_req)
    cdp.on("Network.loadingFinished", on_done)
    cdp.on("Network.loadingFailed", on_done)
    cdp.send("Network.enable")

    page.set_viewport_size(WIDE)
    page.wait_for_timeout(400)
    page.evaluate(f"() => {d}.cpResetPanes()")

    # 8. ＋シェル（1 ペイン）→ xterm の中で ⌘\ → ＋シェルが新しい葉へ
    s1 = open_shell()
    single = settled(s1) if s1 else None
    in_xterm = page.evaluate("() => !!document.activeElement?.classList.contains('xterm-helper-textarea')")
    page.keyboard.press("Meta+Backslash")
    split = wait_count(2)
    st = panes()
    fresh = st["focused"]
    fresh_empty = next((x["sel"] is None for x in st["leaves"] if x["id"] == fresh), False)
    s2 = open_shell()
    wait_subs(2)
    st = panes()
    lv = st["leaves"]
    check(bool(s1 and s2 and single) and in_xterm and split and fresh_empty and st["count"] == 2
          and page.evaluate(VISIBLE_HEADS) == 2 and [x["term"] for x in lv] == [s1, s2] and lv[1]["id"] == fresh
          and st["streams"] == 1 and sorted(st["subs"]) == sorted([s1, s2]),
          "R111-8 xterm の中の ⌘\\ で分かれ、＋シェルは新しい葉に入る（葉 2・見出し 2・subs 別の 2 本・streams 1）",
          json.dumps({"s1": s1, "s2": s2, "single": single, "inXterm": in_xterm, "split": split,
                      "freshEmpty": fresh_empty, "leaves": lv, "streams": st["streams"], "subs": st["subs"]}))
    if not (s1 and s2 and len(lv) == 2):
        check(False, "R111-9〜12 は 8 の 2 ペインが前提", "8 が成り立たないので先へ進めない")
        return
    la, lb = lv[0]["id"], lv[1]["id"]

    # 9. 各ペインに別の印を打つ → 自分の印だけ
    page.click(f'#cp-xterm .cppane[data-pane="{la}"] .xterm')
    page.keyboard.type("echo PANE_A_$((20+22))")
    page.keyboard.press("Enter")
    page.click(f'#cp-xterm .cppane[data-pane="{lb}"] .xterm')
    page.keyboard.type("echo PANE_B_$((30+3))")
    page.keyboard.press("Enter")
    ok_a = js_wait(f"([id, n]) => {d}.termText(id).includes(n)", [s1, "PANE_A_42"])
    ok_b = js_wait(f"([id, n]) => {d}.termText(id).includes(n)", [s2, "PANE_B_33"])
    ta, tb = text(s1), text(s2)
    check(ok_a and ok_b and "PANE_B" not in ta and "PANE_A" not in tb,
          "R111-9 各ペインの xterm に打った印は自分の端末にだけ出る（相手の印もエコーも無い）",
          f"A: {ta[-160:]!r} / B: {tb[-160:]!r}")

    # 10. resize が葉ごとに届く（cols は 1 ペインより小さく・rows は揃って見出しのぶん少ない）
    sa, sb = settled(s1), settled(s2)
    head_h = page.evaluate("() => document.querySelector('#cp-xterm > .cppane:not([hidden]) > .cppane-head')"
                           "?.getBoundingClientRect().height || 0")
    cell_h = (panes().get("cell") or {}).get("h") or 0
    lo = math.floor(head_h / cell_h) if cell_h else 1
    hi = math.ceil(head_h / cell_h) if cell_h else 99
    diff = single[1] - sa[1] if sa else None
    check(bool(sa and sb) and sa[0] < single[0] and sb[0] < single[0] and sa[1] == sb[1]
          and diff is not None and max(1, lo) <= diff <= hi,
          f"R111-10 サーバーの cols は両方とも 1 ペインより小さく、rows は揃って見出し（{head_h:.0f}px）のぶん少ない",
          json.dumps({"single": single, "a": sa, "b": sb, "rowsDiff": diff, "want": [lo, hi], "cellH": cell_h}))

    # 11. 再読み込み → 木と端末 id が戻る・✕ で 1 枚・死んだ端末 id の葉は空
    want = [(x["id"], x["term"]) for x in panes()["leaves"]]
    boot(page)
    back = wait_count(2) and wait_shown(s1) and wait_shown(s2) and wait_subs(2)
    st = panes()
    alive = alive_ids()
    check(back and [(x["id"], x["term"]) for x in st["leaves"]] == want and st["streams"] == 1
          and s1 in alive and s2 in alive,
          "R111-11 再読み込みで木と端末 id が戻る（daemon の端末は生きたまま・接続 1 本）",
          json.dumps({"want": want, "got": [(x["id"], x["term"]) for x in st["leaves"]], "streams": st["streams"],
                      "alive": alive}))
    page.click(f'#cp-xterm .cppane[data-pane="{lb}"] .cppane-close')
    one = wait_count(1) and wait_subs(1)
    st = panes()
    alive = alive_ids()
    check(one and st["subs"] == [s1] and st["leaves"][0]["term"] == s1 and s2 in alive
          and page.evaluate(VISIBLE_HEADS) == 0,
          "R111-11 見出しの ✕ で 1 枚に戻り subs 1 本（閉じたペインの端末は止めない）",
          json.dumps({"leaves": st["leaves"], "subs": st["subs"], "alive": alive}))
    dead = {"v": 1, "focus": "p2", "root": {"id": "s2", "dir": "h", "ratio": 0.5,
            "a": {"id": "p1", "sel": f"term:{s1}"}, "b": {"id": "p2", "sel": f"term:{DEAD_TERM}"}}}
    page.evaluate("([k, v]) => localStorage.setItem(k, v)", [PANES_KEY, json.dumps(dead)])
    streams_urls = []

    def on_request(r):
        if "/api/term/stream" in r.url:
            streams_urls.append(r.url)

    page.on("request", on_request)
    boot(page)
    restored = wait_count(2) and wait_shown(s1) and wait_subs(1)
    st = panes()
    p2 = next((x for x in st["leaves"] if x["id"] == "p2"), {})
    p1 = next((x for x in st["leaves"] if x["id"] == "p1"), {})
    body = page.evaluate(PANE_BODY, "p2")
    page.remove_listener("request", on_request)
    check(restored and p2.get("sel") is None and "empty" in body and p1.get("term") == s1
          and not any(DEAD_TERM in u for u in streams_urls),
          "R111-11 一覧に無い端末 id を保存に混ぜて開くとその葉は空（その id を購読しに行かない）",
          json.dumps({"leaves": st["leaves"], "body": body, "streams": streams_urls[-2:]}))

    # 12. 接続の実測: 4 本のシェルを 2×2 に置き、一覧 20 回と打鍵の往復 10 回
    page.evaluate(f"() => {d}.cpAssign('p2', 'term:{s2}')")
    wait_shown(s2)
    ok_v1 = page.evaluate(f"() => {d}.cpSplit('p1', 'v')")
    s3 = open_shell() if ok_v1 else None
    ok_v2 = page.evaluate(f"() => {d}.cpSplit('p2', 'v')")
    s4 = open_shell() if ok_v2 else None
    four = wait_subs(4)
    st = panes()
    lv = st["leaves"]
    terms4 = [x["term"] for x in lv]
    check(four and st["count"] == 4 and all(x["visible"] for x in lv) and sorted(terms4) == sorted([s1, s2, s3, s4])
          and None not in terms4 and st["streams"] == 1 and len(alive_ids()) == 4,
          "R111-12 2×2 に本物のシェル 4 本（MAX_TERMS）・購読は接続 1 本（streams 1）で 4 本",
          json.dumps({"split": [ok_v1, ok_v2], "leaves": lv, "streams": st["streams"], "subs": st["subs"]}))
    if not four or None in terms4:
        return
    page.wait_for_timeout(300)
    peak.update(on=True, streams=sum(1 for k, _ in inflight.values() if k == "streams"), long=len(inflight), opened=0)
    page.evaluate("() => { performance.setResourceTimingBufferSize(2000); performance.clearResourceTimings(); }")
    for r in range(LIST_ROUNDS):
        page.evaluate(LIST_BURST, [LIST_BATCH, r])
    timings = page.evaluate(LIST_TIMINGS)
    waits = [t["wait"] for t in timings if t["rs"] > 0]
    totals = [t["total"] for t in timings]
    rts = []
    for i in range(ROUND_TRIPS):
        lf = lv[i % len(lv)]
        page.click(f'#cp-xterm .cppane[data-pane="{lf["id"]}"] .xterm')
        page.keyboard.type(f"echo MARK_{i}_$((1000+{i}))")
        page.wait_for_timeout(120)          # 打った文字のエコーが落ち着いてから（往復の起点は Enter）
        page.evaluate(START_ROUND_TRIP, [lf["term"], f"MARK_{i}_{1000 + i}"])
        page.keyboard.press("Enter")
        js_wait("() => window.__r111rt !== null", None, 9000)
        rt = page.evaluate("() => window.__r111rt")
        rts.append(rt if isinstance(rt, (int, float)) else -1)
    still_one = panes()["streams"] == 1
    peak["on"] = False
    cdp.detach()
    # サーバーから見た購読者（端末ごとの viewers）も 1 人ずつ＝止めた古い購読が残っていない（切断はサーバーの ping＝3 秒で気づく）
    end = time.monotonic() + 8
    viewers = {}
    while True:
        viewers = {t["id"]: t["viewers"] for t in terms(page) if t["alive"]}
        if (len(viewers) == 4 and all(v == 1 for v in viewers.values())) or time.monotonic() > end:
            break
        page.wait_for_timeout(250)
    one_each = len(viewers) == 4 and all(v == 1 for v in viewers.values())
    load1 = os.getloadavg()[0]
    ncpu = os.cpu_count() or 1
    busy = load1 > ncpu
    k = 2 if busy else 1
    w95, r95 = p95(waits), p95([x for x in rts if x >= 0])
    print(f"  ・ R111-12 実測: /api/term/list の待ち行列（requestStart − fetchStart）p95 {w95:.1f}ms・最大 {max(waits or [0]):.1f}ms"
          f"（{len(waits)} 件・応答まで p95 {p95(totals):.1f}ms）／打鍵の往復 p95 {r95:.0f}ms・中央 {sorted(rts)[len(rts) // 2]:.0f}ms"
          f"（{len(rts)} 回）／長い接続の同時の最大 {peak['long']} 本（うち端末 {peak['streams']} 本・張り直し {peak['opened']} 回）"
          f"・サーバーの viewers {sorted(viewers.values())}"
          f"／load {load1:.1f}・CPU {ncpu}")
    if busy:
        print(f"  ⚠ R111-12 負荷が高い（load {load1:.1f} ＞ CPU {ncpu}）＝閾値を 2 倍（{WAIT_P95_MS * k}ms・{ROUND_P95_MS * k}ms）で見た")
    check(len(waits) == LIST_BATCH * LIST_ROUNDS and len(rts) == ROUND_TRIPS and all(x >= 0 for x in rts)
          and still_one and peak["streams"] == 1 and peak["long"] <= 2 and one_each
          and w95 < WAIT_P95_MS * k and r95 < ROUND_P95_MS * k,
          f"R111-12 接続の実測: 待ち行列 p95 {w95:.1f}ms < {WAIT_P95_MS * k}ms・往復 p95 {r95:.0f}ms < {ROUND_P95_MS * k}ms"
          f"（4 本の端末を出したまま・端末の接続は同時に 1 本・events と合わせて ≤2 本・サーバーの viewers は各 1）",
          json.dumps({"waits": [round(x, 1) for x in waits], "roundTrips": [round(x, 1) for x in rts],
                      "streams1": still_one, "peak": {n: v for n, v in peak.items() if n != "on"}, "viewers": viewers}))
    # 後片付け: 4 本とも止める（サーバーを止める前にシェルを残さない）
    for tid in alive_ids():
        page.evaluate("""id => fetch('/api/term/close', { method: 'POST',
          headers: { 'X-Office-Local': '1', 'Content-Type': 'application/json' }, body: JSON.stringify({ id }) })""", tid)
    page.wait_for_timeout(600)


FOLLOW_WAIT_S = 20                            # 13: /clear から /api/term/list の session が替わるまでの上限（本番の目安は 8 秒・負荷の余裕）
TERMINAL_PREF = "try { localStorage.setItem('aioffice.cockpit.center', 'terminal'); } catch (e) {}"
STILL_MS = 4500                               # 端末の一覧の取り直し（3 秒）と描き直しを 1 回は跨いで、宛先が勝手に替わらないかを見る


def _own_server(port, env):
    """13・14 用の自分の daemon（一時 HOME・偽の claude）。立たなければ None。"""
    proc = subprocess.Popen([sys.executable, str(ROOT / "server" / "office_server.py"), "--port", str(port)],
                            cwd=str(ROOT), env={**os.environ, **env}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import socket
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.2):
                return proc
        except OSError:
            time.sleep(.1)
    proc.terminate()
    proc.wait(timeout=5)
    return None


def _api(port, method, path, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"X-Office-Local": "1", "Content-Type": "application/json",
                                          "Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read().decode("utf-8") or "null")


def session_follow_section(browser, check, world, errors):
    """R144-M3-S1c の節 13〜17（端末の会話が替わっても葉の宛先は替えない＝本人の裁定 2026-11-27）。自分の daemon と一時 HOME で回し、
    端末は閉じて終える。"""
    d = "window.__office.debug"
    with tempfile.TemporaryDirectory(prefix="cockpit-s1c-") as temp:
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
        proc = _own_server(port, {"OFFICE_HOME": str(home), "OFFICE_DATA": str(home / "data"),
                                  "OFFICE_CONFIG": str(home / "data" / "office_config.json"), "OFFICE_CLAUDE_BIN": fake,
                                  "OFFICE_AGENTS_CLI": "1", "OFFICE_IDENTITY": "0", "OFFICE_PTY_SHELL": "/bin/sh", "PS1": "$ "})
        if proc is None:
            check(False, "R144-M3-S1c 13 の daemon が立たない", "")
            return
        page = None
        try:
            term = _api(port, "POST", "/api/term/open", {"kind": "claude", "projectId": project})["term"]
            tid, s0 = term["id"], term["session"]
            current = {"w": roster_with(world, s0)}
            page = browser.new_page(viewport=VIEW, device_scale_factor=1)
            page.on("pageerror", lambda e: errors.append(f"pageerror(13): {e}"))
            page.on("console", lambda m: errors.append(f"console.error(13): {m.text}") if m.type == "error" else None)
            page.on("response", lambda r: errors.append(f"HTTP {r.status}(13): {r.url.split('?')[0]}") if r.status >= 400 else None)
            page.add_init_script(TERMINAL_PREF)
            page.route("**/api/office*", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(current["w"], ensure_ascii=False)))
            # 16: 指示シートの会話の欄（一時 HOME に記録の無い会話＝本物は 404）は空の会話で返す
            page.route("**/api/session/dialog*", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps({"ok": True, "messages": [], "depth": 0})))
            page.goto(f"http://127.0.0.1:{port}/?ui=cockpit", wait_until="domcontentloaded")
            page.wait_for_function("() => window.__office && window.__office.inject", timeout=20000)
            page.evaluate("w => window.__office.inject(w)", current["w"])
            page.wait_for_selector(".cproom", timeout=20000)

            def leaf(i=0):
                return page.evaluate(f"(i) => {d}.panes().leaves[i] || null", i)

            def wait_leaf(sel, timeout=15000, i=0, term=None):
                try:
                    page.wait_for_function(f"([i, s, t]) => {{ const l = {d}.panes().leaves[i]; return !!l && l.sel === s && l.term === t; }}",
                                           arg=[i, sel, term or tid], timeout=timeout)
                    return True
                except Exception:  # noqa: BLE001 — 待ちの失敗は検査の赤にする
                    return False

            def shown(term=None):
                return page.evaluate("""id => { const e = document.querySelector(`.cpxt[data-term="${id}"]`);
                  return !!e && !e.hidden && !!e.closest('#cp-xterm') && !document.querySelector('#cp-xterm').hidden; }""", term or tid)

            def server_session(old, timeout=FOLLOW_WAIT_S, term=None):
                start, end = time.monotonic(), time.monotonic() + timeout
                while time.monotonic() < end:
                    got = next((t for t in _api(port, "GET", "/api/term/list")["terms"] if t["id"] == (term or tid)), None)
                    if got and got["session"] != old:
                        return got, time.monotonic() - start
                    time.sleep(0.25)
                return None, timeout

            def type_line(line, term=None):
                """端末の入力の口へ 1 行（本人が端末で打つのと同じ打鍵）。"""
                _api(port, "POST", "/api/term/input", {"id": term or tid,
                                                       "data": base64.b64encode(line.encode("utf-8") + b"\r").decode("ascii")})

            def inject(*sids):
                current["w"] = roster_with(world, *sids)
                page.evaluate("w => window.__office.inject(w)", current["w"])

            def sheet_state():
                return page.evaluate("""() => ({ hidden: document.querySelector('#sheet').hidden,
                  target: window.__office.debug.sheetTarget(),
                  draft: document.querySelector('#composeinput')?.value || '',
                  toast: [...document.querySelectorAll('#toast .tmsg')].map((t) => t.textContent) })""")

            def open_sheet(sid):
                page.click(f'.pxrow[data-session="{sid}"]')
                page.wait_for_function(f"(s) => {d}.sheetTarget() === s", arg=sid, timeout=5000)

            def clear_toasts():
                page.evaluate("() => { for (const t of document.querySelectorAll('#toast .tmsg')) t.remove(); }")

            def foot_moved():
                """1 枚のときの足元の 1 行（見えているか・文言）"""
                return page.evaluate("""() => { const b = document.querySelector('#cp-term-moved');
                  return { shown: !!b && !b.hidden, text: document.querySelector('#cp-term-moved-text')?.textContent || '',
                    go: document.querySelector('#cp-term-moved-go')?.textContent || '' }; }""")

            def wait_foot_moved(timeout=FOLLOW_WAIT_S * 1000):
                try:
                    page.wait_for_function("() => { const b = document.querySelector('#cp-term-moved'); return !!b && !b.hidden; }",
                                           timeout=timeout)
                    return True
                except Exception:  # noqa: BLE001 — 待ちの失敗は検査の赤にする
                    return False

            def stays(sel, term=None, i=0, ms=STILL_MS):
                """葉の sel と出している端末が ms の間ずっと同じか（宛先が勝手に替わらない）"""
                end = time.monotonic() + ms / 1000
                while time.monotonic() < end:
                    got = leaf(i)
                    if not got or got["sel"] != sel or got["term"] != (term or tid):
                        return False
                    page.wait_for_timeout(250)
                return True

            page.evaluate(f"(s) => {d}.select(s, {{ focus: false }})", s0)
            ready = wait_leaf(s0)
            try:
                page.wait_for_function(f"(id) => {d}.termText(id).includes('SMOKE claude READY')", arg=tid, timeout=15000)
                booted = True
            except Exception:  # noqa: BLE001
                booted = False
            check(ready and booted and shown(), "R144-M3-S1c 13 前提: 一覧に居る会話の葉（sel＝会話の sid）が偽の claude の端末を出す",
                  json.dumps({"leaf": leaf(), "booted": booted, "shown": shown()}, ensure_ascii=False))

            # 13. 端末で /clear（打鍵は画面から）→ サーバーの結びが替わる → 葉の sel・選びは古い会話のまま（端末は出たまま・足元に 1 行）
            page.click(f'.cpxt[data-term="{tid}"] .xterm')
            page.keyboard.type("/clear")
            page.keyboard.press("Enter")
            got, took = server_session(s0)
            s1 = got["session"] if got else None
            listed = _api(port, "GET", "/api/term/list")
            print(f"  ・ R144-M3-S1c 13 実測: /clear から /api/term/list の session が替わるまで {took:.1f} 秒（目安 8 秒・上限 {FOLLOW_WAIT_S} 秒）")
            check(bool(got) and got["linkState"] == "ok" and isinstance(got["identityAgeSec"], int)
                  and "pid" not in json.dumps(listed),
                  "R144-M3-S1c 13 端末で /clear → サーバーの session が新しい会話へ（linkState ok・identityAgeSec は数・pid は載らない）",
                  json.dumps({"got": got, "took": round(took, 1)}, ensure_ascii=False))
            noticed = wait_foot_moved()
            held13 = stays(s0)
            foot = foot_moved()
            picked = page.evaluate(f"() => {d}.selected()")
            check(noticed and held13 and picked == s0 and shown()
                  and foot["text"] == "この端末は新しい会話に移りました" and foot["go"] == "切り替える",
                  "R144-M3-S1c 13 端末の会話が替わっても葉の sel と選びは古い会話のまま（端末は出たまま・足元に 1 行と［切り替える］）",
                  json.dumps({"leaf": leaf(), "foot": foot, "selected": picked}, ensure_ascii=False))
            page.click("#cp-term-moved-go")
            switched = wait_leaf(f"term:{tid}")
            inject(s0, s1)
            moved = wait_leaf(s1) if s1 else False
            check(switched and moved and shown() and not foot_moved()["shown"],
                  "R144-M3-S1c 13 ［切り替える］で本人の選び（新しい会話は台帳に無い＝term:<id>）→ 台帳に現れたらその会話へ（端末は同じ・1 行は消える）",
                  json.dumps({"leaf": leaf(), "foot": foot_moved()}, ensure_ascii=False))

            # 14. 分けたペイン: 選んでいない葉の端末を /clear → その葉の sel はそのまま・見出しに 1 行（選んでいる空の葉はそのまま）
            page.set_viewport_size(WIDE)
            page.wait_for_timeout(400)
            first = page.evaluate(f"() => {d}.panes().focused")
            split = page.evaluate(f"(id) => {d}.cpSplit(id, 'h')", first)
            fresh = page.evaluate(f"() => {d}.panes().focused")
            type_line("/clear")
            got2, took2 = server_session(s1)
            s2 = got2["session"] if got2 else None
            head = f'#cp-xterm > .cppane[data-pane="{first}"] .cppane-moved'
            try:
                page.wait_for_function("(q) => { const b = document.querySelector(q); return !!b && !b.hidden; }", arg=head,
                                       timeout=FOLLOW_WAIT_S * 1000)
                headed = True
            except Exception:  # noqa: BLE001 — 待ちの失敗は検査の赤にする
                headed = False
            held14 = stays(s1, i=0)
            st = page.evaluate(f"() => {d}.panes()")
            other = next((x for x in st["leaves"] if x["id"] == fresh), {})
            check(bool(split) and bool(got2) and headed and held14 and st["focused"] == fresh and other.get("sel") is None,
                  "R144-M3-S1c 14 分けたペインで選んでいない葉の端末の会話が替わっても、その葉の sel はそのまま（見出しに 1 行と［切り替える］・"
                  "選んでいる空の葉はそのまま）",
                  json.dumps({"split": split, "got": got2, "headed": headed, "panes": st["leaves"], "focused": st["focused"]},
                             ensure_ascii=False))
            # 14b 見出しの［切り替える］→ その葉が本人の選び（term:<id>）→ 台帳に現れたらその会話へ
            page.click(f'#cp-xterm > .cppane[data-pane="{first}"] .cppane-moved-go')
            switched14 = wait_leaf(f"term:{tid}", i=0)
            inject(s0, s1, s2)
            back14 = wait_leaf(s2, i=0)
            check(switched14 and back14,
                  "R144-M3-S1c 14 見出しの［切り替える］でその葉が本人の選び（term:<id>）→ 台帳に現れたらその会話へ",
                  json.dumps({"panes": page.evaluate(f"() => {d}.panes()")["leaves"]}, ensure_ascii=False))
            # 14c 1 端末 1 ペイン: もう一度 /clear（その葉は s2 のまま鍵で端末を出す）→ 別の葉で新しい会話を選ぶ → 前の葉の結びは外れる
            type_line("/clear")
            got3, _t3 = server_session(s2)
            s3 = got3["session"] if got3 else None
            inject(s0, s1, s2, s3)
            # 画面が端末の移動を知った（s3 のタブに「打てる端末」の ▸）＝選んだ時点で選んだ葉がその端末を出す（本人の選びの時点で 1 端末 1 ペイン）
            page.wait_for_function("""(s) => !!document.querySelector(`#cp-tabs .cptab[data-session="${s}"] .live`)""", arg=s3,
                                   timeout=15000)
            page.evaluate(f"(id) => {d}.cpFocusPane(id)", fresh)
            page.evaluate(f"(s) => {d}.select(s, {{ focus: false }})", s3)
            try:
                page.wait_for_function(f"([a, b, t]) => {{ const ls = {d}.panes().leaves; const la = ls.find((l) => l.id === a);"
                                       f" const lb = ls.find((l) => l.id === b); return !!la && !!lb && lb.term === t && la.term === null; }}",
                                       arg=[first, fresh, tid], timeout=15000)
                claimed = True
            except Exception:  # noqa: BLE001
                claimed = False
            in_fresh = page.evaluate("""([id, t]) => !!document.querySelector(`#cp-xterm > .cppane[data-pane="${id}"] .cpxt[data-term="${t}"]`)""",
                                     [fresh, tid])
            st = page.evaluate(f"() => {d}.panes()")
            check(claimed and in_fresh,
                  "R144-M3-S1c 14 1 端末 1 ペイン: 別の葉で新しい会話を選ぶと、鍵で同じ端末を出していた葉の結びは外れる（同じ xterm を 2 つのペインへ移さない）",
                  json.dumps({"panes": st["leaves"], "inFresh": in_fresh}, ensure_ascii=False))
            page.evaluate(f"(id) => {d}.cpClosePane(id)", first)
            page.set_viewport_size(VIEW)

            # 15. 1 枚の葉: 端末がまだ見せている会話が台帳から先に消えた → 葉は term:<id>（台帳の先頭で埋めない）・その会話のシートは閉じる
            ready15 = wait_leaf(s3)
            open_sheet(s3)
            clear_toasts()
            inject(s0, s1, s2)                                 # 端末はまだ s3 を見せている（/clear の前）
            kept15 = wait_leaf(f"term:{tid}")
            page.wait_for_timeout(1500)                        # 1 枚の埋め直し（台帳の先頭）が後から来ないか
            still15 = wait_leaf(f"term:{tid}", timeout=500)
            try:
                page.wait_for_function("() => document.querySelector('#sheet').hidden", timeout=8000)
            except Exception:  # noqa: BLE001
                pass
            sheet15 = sheet_state()
            type_line("/clear")
            got15, _t15 = server_session(s3)
            s4 = got15["session"] if got15 else None
            inject(s0, s1, s4)
            moved15 = wait_leaf(s4) if s4 else False
            check(ready15 and kept15 and still15 and moved15 and shown() and sheet15["hidden"] and sheet15["target"] is None
                  and any("相手が変わった" in t for t in sheet15["toast"]),
                  "R144-M3-S1c 15 端末がまだ見せている会話が台帳から先に消えても、1 枚の葉は term:<id> で端末を保つ（台帳の先頭で埋めない）・"
                  "その会話の指示シートは閉じて知らせる → 新しい会話が台帳に現れたらその会話へ",
                  json.dumps({"ready": ready15, "kept": kept15, "still": still15, "moved": moved15, "sheet": sheet15, "leaf": leaf()},
                             ensure_ascii=False))

            # 16. 指示シートを開いたまま端末の会話が台帳の会話へ替わる（/resume）→ シートの宛先も葉の sel も古い会話のまま
            clear_toasts()
            open_sheet(s4)
            type_line(f"/resume {s1}")
            server_session(s4)
            noticed16 = wait_foot_moved()
            held16 = stays(s4)
            sheet16 = sheet_state()
            check(noticed16 and held16 and not sheet16["hidden"] and sheet16["target"] == s4,
                  "R144-M3-S1c 16 指示シートを開いたまま端末の会話が台帳の会話へ替わっても、シートの宛先も葉の sel も古い会話のまま（足元に 1 行）",
                  json.dumps({"sheet": sheet16, "leaf": leaf()}, ensure_ascii=False))
            # 16b 書きかけがあるまま［切り替える］→ 本人の select の道＝閉じて知らせる（書きかけを新しい会話へ流用しない）
            page.fill("#composeinput", "書きかけの指示")
            page.click("#cp-term-moved-go")
            switched16 = wait_leaf(s1)
            try:
                page.wait_for_function("() => document.querySelector('#sheet').hidden", timeout=8000)
            except Exception:  # noqa: BLE001
                pass
            sheet16b = sheet_state()
            check(switched16 and sheet16b["hidden"] and sheet16b["draft"] == "" and any("相手が変わった" in t for t in sheet16b["toast"]),
                  "R144-M3-S1c 16b 書きかけのある指示シートは、［切り替える］（本人の select）で閉じて知らせる（別の会話へ流用しない）",
                  json.dumps({"sheet": sheet16b, "leaf": leaf()}, ensure_ascii=False))
            # 16c 書きかけが無いまま［切り替える］→ 本人の select の道＝シートを新しい会話へ向け直す
            open_sheet(s1)
            type_line(f"/resume {s0}")
            server_session(s1)
            noticed16c = wait_foot_moved()
            page.click("#cp-term-moved-go")
            switched16c = wait_leaf(s0)
            try:
                page.wait_for_function(f"(s) => {d}.sheetTarget() === s", arg=s0, timeout=8000)
            except Exception:  # noqa: BLE001
                pass
            sheet16c = sheet_state()
            check(noticed16c and switched16c and not sheet16c["hidden"] and sheet16c["target"] == s0,
                  "R144-M3-S1c 16c 書きかけの無い指示シートは、［切り替える］（本人の select）で新しい会話へ向け直す",
                  json.dumps({"sheet": sheet16c, "leaf": leaf()}, ensure_ascii=False))
            page.click("#sheetclose")
            page.wait_for_function("() => document.querySelector('#sheet').hidden", timeout=5000)

            # 17. 同じ会話を 2 本の端末が見せる（/resume）→ 葉は見ていた端末のまま（sid の先頭一致で先に開いた端末へ移らない）
            term2 = _api(port, "POST", "/api/term/open", {"kind": "claude", "projectId": project})["term"]
            tid2, u0 = term2["id"], term2["session"]
            inject(s0, s1, u0)
            page.evaluate(f"(s) => {d}.select(s, {{ focus: false }})", u0)
            ready17 = wait_leaf(u0, term=tid2, timeout=20000)
            type_line(f"/resume {u0}")                          # 先に開いた端末（一覧の先頭）も同じ会話へ
            server_session(s0)
            held17 = stays(u0, term=tid2)
            check(ready17 and held17 and shown(tid2) and not foot_moved()["shown"],
                  "R144-M3-S1c 17 同じ会話を 2 本の端末が見せる間、葉は見ていた端末のまま（sid の先頭一致で先に開いた端末へ移らない）",
                  json.dumps({"ready": ready17, "held": held17, "leaf": leaf()}, ensure_ascii=False))
            # 17b 見ていた端末が別の会話へ移る（/clear）→ 葉は見ていた端末のまま（その会話を見せる先に開いた端末へ結び直さない）・1 行
            type_line("/clear", term=tid2)
            got17, _t17 = server_session(u0, term=tid2)
            s6 = got17["session"] if got17 else None
            noticed17 = wait_foot_moved()
            held17b = stays(u0, term=tid2)
            check(bool(s6) and noticed17 and held17b and shown(tid2),
                  "R144-M3-S1c 17b 見ていた端末が別の会話へ移っても、葉は見ていた端末のまま（同じ会話を見せる別の端末へ結び直さない・1 行）",
                  json.dumps({"held": held17b, "leaf": leaf(), "foot": foot_moved()}, ensure_ascii=False))
            # 17c ［切り替える］: 新しい会話を見せる端末が 2 本（先に開いた端末も /resume）でも、見ていた端末に結ぶ
            type_line(f"/resume {s6}")
            server_session(u0)
            inject(s0, s1, u0, s6)
            # 画面が先に開いた端末の移動を知った（u0 の会話を見せる端末が無くなった＝タブの ▸ が消える）
            page.wait_for_function(f"""(s) => {{ const b = document.querySelector(`#cp-tabs .cptab[data-session="${{s}}"]`);
              return !!b && !b.querySelector('.live'); }}""", arg=u0, timeout=15000)
            page.click("#cp-term-moved-go")
            switched17 = wait_leaf(s6, term=tid2)
            held17c = stays(s6, term=tid2)
            check(switched17 and held17c and shown(tid2),
                  "R144-M3-S1c 17c ［切り替える］で、新しい会話を見せる端末が 2 本でも見ていた端末に結ぶ（sid の先頭一致で先に開いた端末へ移らない）",
                  json.dumps({"leaf": leaf()}, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001 — 前提の崩れ（API・待ち）は赤として数える
            check(False, "R144-M3-S1c 13〜17 が途中で止まった", f"{type(exc).__name__}: {exc}")
        finally:
            try:
                for t in _api(port, "GET", "/api/term/list")["terms"]:
                    _api(port, "POST", "/api/term/close", {"id": t["id"]})
            except Exception as exc:  # noqa: BLE001 — 片づけの失敗は理由を添えて続ける
                errors.append(f"13 の端末の片づけ: {type(exc).__name__}")
            if page is not None:
                page.close()
            proc.terminate()
            proc.wait(timeout=5)


def main_session_follow():
    """`--only-session-follow`: R144-M3-S1c の節 13〜17 だけ（守りの変異を当てて赤を確かめる検査用・自分の daemon・一時 HOME）。"""
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    ng, errors = 0, []

    def check(ok, label, detail=""):
        nonlocal ng
        print(f"  {'✓' if ok else '✗'} {label}{'' if ok else f' — {detail}'}")
        if not ok:
            ng += 1

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=SWIFTSHADER)
        try:
            session_follow_section(browser, check, world, errors)
        finally:
            browser.close()
    check(not errors, "console.error / pageerror / HTTP エラー = 0（13〜17）", "; ".join(errors[:4]))
    print("✅ cockpit 端末スモーク（13〜17）green" if not ng else f"❌ cockpit 端末スモーク（13〜17）{ng} 件")
    return 1 if ng else 0


def main():
    from playwright.sync_api import sync_playwright

    world = json.loads(WORLD.read_text(encoding="utf-8"))
    ng, errors = 0, []

    def check(ok, label, detail=""):
        nonlocal ng
        print(f"  {'✓' if ok else '✗'} {label}{'' if ok else f' — {detail}'}")
        if not ok:
            ng += 1

    # ログインシェルは本人の設定（プロンプト・プラグイン）で遅く・非決定になる＝素の sh で固定する
    port = free_port()
    proc = start_server(port, extra_env={"OFFICE_PTY_SHELL": "/bin/sh", "PS1": "$ "})
    url = f"http://127.0.0.1:{port}/?ui=cockpit"

    def boot(page):
        # networkidle は使わない。live（?t= 無し）では /api/events が繋ぎっぱなし＝永久に idle にならない
        # （固定時刻の cockpit_smoke が networkidle で通るのは SSE を張らないから）
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_function("() => window.__office && window.__office.inject", timeout=20000)
        page.evaluate("w => window.__office.inject(w)", world)
        page.wait_for_selector(".cproom", timeout=20000)
        page.wait_for_timeout(300)

    # 画面の中身は xterm のバッファから読む（DOM の行は見えている範囲しか描かれない＝取りこぼす）
    def screen_text(page):
        return page.evaluate("() => window.__office.debug.termText()")

    def wait_text(page, needle, timeout=6000):
        try:
            page.wait_for_function("n => window.__office.debug.termText().includes(n)",
                                   arg=needle, timeout=timeout)
            return True
        except Exception:  # noqa: BLE001
            return False

    def terms(page):
        return page.evaluate("""async () => {
          const r = await fetch('/api/term/list', { headers: { 'X-Office-Local': '1' } });
          return (await r.json()).terms;
        }""")

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=SWIFTSHADER)
            page = browser.new_page(viewport=VIEW, device_scale_factor=1)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console",
                    lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
            # 4xx/5xx は URL ごと記録する（console の「404」だけではどれか分からず直せない）
            page.on("response", lambda r: errors.append(
                f"HTTP {r.status} {r.request.method} {r.url.split(str(port), 1)[-1]}") if r.status >= 400 else None)
            boot(page)

            # 1. ＋ 端末 → シェルを開く
            page.click("#cp-term-new")
            page.click("#cp-new-shell")
            # R121: 素のシェルは会話の記録が無い＝作業ビューに出すものが無い→いつも端末・切替（作業⇄ターミナル）は出さない
            #（記録のある claude のセッションの既定＝作業ビューと切替と保存は cockpit_r111_panes_smoke の R121 が見る）
            page.wait_for_function("() => document.querySelector('#cp-term').classList.contains('live')", timeout=8000)
            shell_direct = page.evaluate("() => document.querySelector('#cp-activity-toggle').hidden")
            check(shell_direct, "＋ → シェルはすぐ本物の端末（記録が無い＝作業ビューへの切替は出さない）")
            show_terminal(page)
            try:
                page.wait_for_selector(".cpxt:not([hidden]) .xterm", timeout=8000)
                opened = True
            except Exception:  # noqa: BLE001
                opened = False
            state = page.evaluate("""() => ({
              live: document.querySelector('#cp-term').classList.contains('live'),
              tab: !!document.querySelector('.cptab.term.sel'),
              dlgHidden: getComputedStyle(document.querySelector('#cp-dlg')).display === 'none',
              note: document.querySelector('#cp-term-note').textContent })""")
            check(opened and state["live"] and state["tab"] and state["dlgHidden"],
                  "＋ → シェル: タブが増え、中央に本物の端末が出る（会話ビューは畳む）", json.dumps(state, ensure_ascii=False))

            # 2. キーボードで打つ → 出力が返る
            page.click(".cpxt:not([hidden]) .xterm")
            page.keyboard.type("echo SMOKE_$((6*7))")
            page.keyboard.press("Enter")
            check(wait_text(page, "SMOKE_42"), "打った文字が pty に届き、出力が画面に返る",
                  screen_text(page)[-300:])

            # 2b. 2 回目以降の打鍵も届く。入力は順番を守る Promise の鎖で送っていて、空振りの flush が
            #     自分自身を返すと鎖が循環して reject し、**最初の塊だけ届いて以降は永久に消えた**（実測）
            page.keyboard.type("echo SECOND_$((5+5))")
            page.keyboard.press("Enter")
            check(wait_text(page, "SECOND_10"), "2 回目以降の打鍵も届く（入力の鎖が途中で死なない）",
                  screen_text(page)[-300:])

            # 3. Ctrl+C
            page.keyboard.type("sleep 30")
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            page.keyboard.press("Control+c")
            page.keyboard.type("echo AFTER_$((3+4))")
            page.keyboard.press("Enter")
            check(wait_text(page, "AFTER_7", timeout=4000), "Ctrl+C で前面のジョブが止まる",
                  screen_text(page)[-300:])

            # 4. 窓の大きさ → サーバー側の cols/rows
            before = terms(page)[0]
            page.set_viewport_size({"width": 1280, "height": 760})
            page.wait_for_timeout(700)
            after = terms(page)[0]
            check((after["cols"], after["rows"]) != (before["cols"], before["rows"]),
                  "窓の大きさがサーバー側の端末に届く",
                  f"{before['cols']}x{before['rows']} → {after['cols']}x{after['rows']}")
            page.set_viewport_size(VIEW)

            # 5. 再読み込みしても端末は生きていて、前の出力が戻る
            tid = terms(page)[0]["id"]
            boot(page)
            page.wait_for_selector(f'.cptab.term[data-session="term:{tid}"]', timeout=8000)
            page.click(f'.cptab.term[data-session="term:{tid}"]')
            show_terminal(page)
            check(wait_text(page, "SMOKE_42"), "再読み込み後も同じ端末に戻れ、前の出力が戻る（backlog）",
                  screen_text(page)[-300:])
            # 戻った出力が二重に積まれていない（hello で消してから backlog を書く）
            count = screen_text(page).count("SMOKE_42")
            check(count == 1, "再接続で出力が二重に積まれない", f"SMOKE_42 が {count} 回")

            # 5b. **再描画でフォーカスを奪わない**（別モデルレビュー high）。端末を見せたまま別の入力欄に
            #     打っている最中にポーリングの再描画が走っても、打鍵が本物のシェルへ流れない
            page.evaluate("""() => { const i = document.createElement('input'); i.id = 'probe-input';
              document.body.append(i); i.focus(); }""")
            for _ in range(3):
                page.evaluate("w => window.__office.inject(w)", world)
                page.wait_for_timeout(120)
            page.wait_for_timeout(300)
            holder = page.evaluate("() => document.activeElement && document.activeElement.id")
            check(holder == "probe-input", "再描画で入力欄のフォーカスを端末へ奪わない", f"フォーカスは {holder}")
            page.evaluate("() => document.getElementById('probe-input')?.remove()")

            # 5c. **購読は見えている 1 本だけ**（隠した端末も繋ぐと HTTP/1.1 の 6 本を食い潰す）
            page.click("#cp-term-new")
            page.click("#cp-new-shell")
            show_terminal(page)
            page.wait_for_timeout(800)
            streams = page.evaluate("() => window.__office.debug.termStreams()")
            check(streams == 1, "購読するのは見えている端末 1 本だけ", f"{streams} 本")
            second = [t for t in terms(page) if t["id"] != tid][0]["id"]

            # 5c'. **タブを往復しても、リングから押し出された過去がスクロールバックに残る**。
            #      ★見分けられるのはここだけ: 出力が少ないと、毎回 reset して頭から流し直しても同じ画面に
            #      なり、この検査は何も証明しない（実際に「毎回頭から」に戻しても通った）。
            #      128KB（サーバーのリング）を超えて流してから往復し、先頭の印がまだ画面に在るかを見る。
            page.click(".cpxt:not([hidden]) .xterm")
            page.keyboard.type("printf '\\033[?2004h\\033[?1h'; echo HEAD_$((50+50)); i=0; "
                               "while [ $i -lt 4300 ]; do echo fill-$i-xxxxxxxxxxxxxxxxxxxxxxxxxx; i=$((i+1)); "
                               "done; echo TAIL_$((7*7))")
            page.keyboard.press("Enter")
            wait_text(page, "TAIL_49", timeout=30000)
            page.wait_for_timeout(300)
            before_modes = page.evaluate("() => window.__office.debug.termModes()")
            had_head = "HEAD_100" in screen_text(page)
            page.click(f'.cptab.term[data-session="term:{tid}"]')
            page.wait_for_timeout(400)
            page.click(f'.cptab.term[data-session="term:{second}"]')
            page.wait_for_timeout(1200)
            after_modes = page.evaluate("() => window.__office.debug.termModes()")
            text = screen_text(page)
            check(had_head and "HEAD_100" in text and text.count("TAIL_49") == 1
                  and before_modes and before_modes["bracketedPaste"] and after_modes == before_modes,
                  "タブを往復しても続きから読む（リング外の過去が残る・画面モードも残る・二重に積まない）",
                  f"HEAD 前 {had_head}→後 {'HEAD_100' in text} / TAIL {text.count('TAIL_49')} 回 / "
                  f"モード {before_modes} → {after_modes}")

            # 5d. **一覧から消えた端末は画面からも捨てる**（別の画面から閉じた等）
            page.evaluate("""id => fetch('/api/term/close', { method: 'POST',
              headers: { 'X-Office-Local': '1', 'Content-Type': 'application/json' },
              body: JSON.stringify({ id }) })""", second)
            page.wait_for_timeout(3800)          # 一覧の取り直し（3 秒）を 1 回は跨ぐ
            left = page.evaluate(f"() => !!document.querySelector('.cpxt[data-term=\"{second}\"]')")
            check(not left, "一覧から消えた端末の xterm を捨てる（DOM とバッファを抱えない）")
            page.click(f'.cptab.term[data-session="term:{tid}"]')

            # 6. 閉じる（b4-mac: 生きている端末はプロセスごと止める＝「終了」の 2 回押し。1 回目では止めない）
            page.click("#cp-term-close")
            page.wait_for_timeout(600)
            armed = page.evaluate("() => { const b = document.getElementById('cp-term-close');"
                                  " return { text: b.textContent, armed: b.classList.contains('armed') }; }")
            still = [t for t in terms(page) if t["alive"] and t["id"] == tid]
            check(bool(still) and armed["armed"],
                  f"閉じる（生きている端末）は 1 回押しただけでは止めない（「{armed['text']}」の 3 秒）",
                  json.dumps({"armed": armed, "alive": still}, ensure_ascii=False))
            page.click("#cp-term-close")
            page.wait_for_timeout(600)
            alive = [t for t in terms(page) if t["alive"]]
            gone = not page.query_selector(f'.cptab.term[data-session="term:{tid}"]')
            check(not alive and gone, "閉じる → 端末が止まり、タブが消える", json.dumps(alive))

            # 7. デモ（?demo=1）では本物の端末に触らない（＋も出さず、一覧も取りに行かない）
            demo = browser.new_page(viewport=VIEW, device_scale_factor=1)
            asked = []
            demo.on("request", lambda r: asked.append(r.url) if "/api/term/" in r.url else None)
            demo.goto(f"http://127.0.0.1:{port}/?ui=cockpit&demo=1", wait_until="domcontentloaded")
            demo.wait_for_selector(".cproom", timeout=20000)
            demo.wait_for_timeout(1500)
            hidden_new = demo.evaluate("() => document.getElementById('cp-term-new').hidden")
            check(hidden_new and not asked, "デモでは本物の端末に触らない（＋無し・一覧を取らない）",
                  f"＋ hidden={hidden_new} / 端末 API {len(asked)} 回")
            demo.close()

            panes_section(page, check, terms, boot)
            session_follow_section(browser, check, world, errors)   # R144-M3-S1c 13・14（自分の daemon）

            check(not errors, "console.error / pageerror / HTTP エラー = 0", "; ".join(errors[:4]))
            browser.close()
    finally:
        proc.terminate()

    print("✅ cockpit 端末スモーク green" if not ng else f"❌ cockpit 端末スモーク {ng} 件")
    return 1 if ng else 0


if __name__ == "__main__":
    sys.exit(main_session_follow() if "--only-session-follow" in sys.argv[1:] else main())
