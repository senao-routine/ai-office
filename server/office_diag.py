#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R105: β の「診断情報をコピー」の中身（Mac の前の人が見てから自分で貼る＝テレメトリではない）。

作るのは数と状態だけの短い文。**会話の本文・フォルダ名・プロジェクト名・セッション名・URL・トークンは入れない**
（office_json から拾うのは counts・setup の真偽・sources の数・relay の % だけ。名前の入る roster/employees は数えるだけ）。
ログは行の中身を写さず、例外の型の名前（`ConnectionResetError` 等）と警告の行数だけ数える。

純関数 `build(office, env, lang)` が文を作り、`collect_env()`／`log_summary()` が Mac の事実を集める。
テスト= tests/test_office_diag.py（名前・パス・本文が混ざらないこと・数が合うこと）。
"""
import platform
import re
import sys
import time
from pathlib import Path

# 例外の型の名前だけを拾う（メッセージ部分は捨てる）。名前に人名やパスは入らない
_EXC_RE = re.compile(r"\b([A-Z][A-Za-z0-9]{2,40}(?:Error|Exception|Warning))\b")
_WARN_RE = re.compile(r"(⚠|Traceback|\bERROR\b|\bError\b)")
# plan.md 追加（E 節の後）: relay_agent.py の WS 切断（server/relay_agent.py:1389 `⚠ WS切断（…生存・連続N回目）`）は
# 自動で戻る（数秒後に再接続・3連続失敗でも10分でHTTP降格→自動復帰・1日15〜20回が平常）。これを素の
# 警告行と同じバケツに数えると「警告 N 行」が本人の目に実際より多く・重く見える（実測: 9日間で診断の
# 警告行の大半がこれだった）。中身（例外メッセージ）は数えない・写さない点は従来どおり。
_WS_RECONNECT_RE = re.compile(r"⚠ WS切断（")
_TAIL_BYTES = 256 * 1024
_LOG_NAMES = ("office.daemon.log", "relay.daemon.log")


def _yn(flag, lang):
    if flag is True:
        return "OK"
    if flag is False:
        return "未設定" if lang == "ja" else "not set"
    return "?"


def log_summary(log_dir):
    """ログの末尾（各 256KiB）から、警告の行数と例外の型の名前の数だけを返す。中身は写さない。"""
    out = {}
    d = Path(log_dir) if log_dir else None
    if not d or not d.is_dir():
        return out
    for name in _LOG_NAMES:
        p = d / name
        try:
            with open(p, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - _TAIL_BYTES))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        warn = 0
        ws_reconnect = 0
        kinds = {}
        for line in text.splitlines():
            if _WS_RECONNECT_RE.search(line):
                ws_reconnect += 1
                continue                      # 自動で戻る切断は別枠＝素の警告行には数えない
            found = _EXC_RE.findall(line)
            if found or _WARN_RE.search(line):
                warn += 1
            for k in found:
                kinds[k] = kinds.get(k, 0) + 1
        out[name] = {"warn": warn, "kinds": kinds, "wsReconnect": ws_reconnect}
    return out


def collect_env(log_dir=None):
    mac = platform.mac_ver()[0] or ""
    return {
        "os": ("macOS " + mac) if mac else platform.system(),
        "arch": platform.machine(),
        "python": "%d.%d.%d" % sys.version_info[:3],
        "logs": log_summary(log_dir),
        "now": time.time(),
    }


def _kinds_text(kinds, limit=4):
    top = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return ", ".join(f"{k} ×{n}" for k, n in top)


# R144-M3-S1a: 識別（動いている会話を事実で見る読み手）の 1 行。env["identity"] は office_identity.summary() に
# 常駐のメモリの「直近の観測の場所」（place）を足した物（数と閉じた鍵だけ）。ここは閉じた鍵の数しか書かない
# ＝名前・パス・セッション id・引数は混ざりようがない（鍵の表に無い物は捨てる）。表は office_identity・session_identity と同じ
_ID_FAILS = ("no_cli", "timeout", "exit", "too_big", "not_json", "not_list")
_ID_WHERE = ("tmux", "gui", "room", "bg", "exec", "app_shell", "other")
_ID_SHAPES = ("resume", "other", "config", "install", "migrate-installer", "setup-token")
_ID_REG = ("missing", "sid", "start")
_ID_P95_MAX_MS = 5000


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _rate(v):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1
    return f"{v * 100:.1f}%" if ok else "?"


def _p95(v, ja):
    if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
        return "?"
    if v > _ID_P95_MAX_MS:
        return "5 秒超" if ja else "over 5 s"
    s = ("%.2f" % (v / 1000)).rstrip("0").rstrip(".")
    return f"≤ {s} 秒" if ja else f"≤ {s} s"


def _closed(d, keys, ja_sep):
    d = d if isinstance(d, dict) else {}
    return ja_sep.join(f"{k} {_count(d.get(k))}" for k in keys if _count(d.get(k)))


def identity_line(idn, lang="ja"):
    """識別の 1 行（ja/en）。idn が辞書でなければ None（行を出さない）。"""
    if not isinstance(idn, dict):
        return None
    ja = lang == "ja"
    sep = "・" if ja else ", "
    q = _count(idn.get("q"))
    if not q:
        return ("識別: まだ照会の記録がありません（常駐が動いている間に数えます）" if ja
                else "Identity: no queries recorded yet (counted while the app runs)")
    hours = _count(idn.get("windowH")) or 24
    fails = _closed(idn.get("why"), _ID_FAILS, sep)
    shapes = _closed(idn.get("cshape"), _ID_SHAPES, sep)
    regm = sum(_count((idn.get("regm") if isinstance(idn.get("regm"), dict) else {}).get(k)) for k in _ID_REG)
    place = _closed(idn.get("place"), _ID_WHERE, sep)
    if ja:
        parts = [
            f"照会 {q}（成功 {_rate(idn.get('okRate'))}・p95 {_p95(idn.get('p95'), True)}"
            + (f"・失敗 {fails}" if fails else "") + "）",
            f"行の pid・sid・開始 {_rate(idn.get('rowsOkRate'))}（鍵の新種 {_count(idn.get('keys'))} 回・"
            f"知らない種類 {_count(idn.get('uk'))} 行）",
            f"ps の数え方との差 ±1 以内 {_rate(idn.get('diffRate'))}（観測 {_count(idn.get('obs'))}"
            + (f"・ps を読めず {_count(idn.get('tfail'))}" if _count(idn.get("tfail")) else "") + "）",
            f"登録簿の食い違い 続いた {_count(idn.get('regp'))}・見えた {regm}",
            f"free を止めた 候補 {_count(idn.get('cand'))} 回" + (f"（{shapes}）" if shapes else "")
            + f"・新種 {_count(idn.get('ukq'))} 回（全会話 {_count(idn.get('ukall'))}）",
            f"孤児の受信待機 {_count(idn.get('orph'))}",
        ]
        if place:
            parts.append(f"直近の場所 {place}")
        return f"識別（直近 {hours} 時間）: " + "／".join(parts)
    parts = [
        f"queries {q} (ok {_rate(idn.get('okRate'))}, p95 {_p95(idn.get('p95'), False)}"
        + (f", fails {fails}" if fails else "") + ")",
        f"rows with pid/sid/start {_rate(idn.get('rowsOkRate'))} (new keys {_count(idn.get('keys'))}, "
        f"unknown kinds {_count(idn.get('uk'))})",
        f"within ±1 of ps {_rate(idn.get('diffRate'))} ({_count(idn.get('obs'))} checks"
        + (f", ps unreadable {_count(idn.get('tfail'))}" if _count(idn.get("tfail")) else "") + ")",
        f"registry mismatches lasting {_count(idn.get('regp'))}, seen {regm}",
        f"free blocked by candidates {_count(idn.get('cand'))}" + (f" ({shapes})" if shapes else "")
        + f", by new kinds {_count(idn.get('ukq'))} (all {_count(idn.get('ukall'))})",
        f"orphan inbox waits {_count(idn.get('orph'))}",
    ]
    if place:
        parts.append(f"last places {place}")
    return f"Identity (last {hours} h): " + " / ".join(parts)


# R144-M3-S1b: agents の待ちを state へ重ねた数の 1 行（門 G2 の e）。env["overlay"] は office_server.overlay_summary()
# の結果（直近の走査の数と経過秒・on は止め札〔agentsOverlay〕）＝数しか無い＝名前・パス・セッション id は混ざらない
def overlay_line(ov, lang="ja"):
    """agents の待ちの重ねの 1 行（ja/en）。ov が辞書でなければ None（行を出さない）。"""
    if not isinstance(ov, dict):
        return None
    ja = lang == "ja"
    if ov.get("on") is False:
        return ("agents の待ちの重ね: 止めてある（office_config.json の agentsOverlay が false）" if ja
                else "Agents waiting overlay: off (agentsOverlay is false in office_config.json)")
    cand, changed, kept, ago = (_count(ov.get(k)) for k in ("cand", "changed", "kept", "ago"))
    if ja:
        return (f"agents の待ちの重ね（直近の走査・{ago} 秒前）: waiting を agents が替えた {changed} 行"
                f"（ask が無く agents が待ちと言った {cand} 行・最後まで waiting {kept} 行）")
    return (f"Agents waiting overlay (last scan, {ago} s ago): changed to waiting by agents {changed} "
            f"(no ask and agents said waiting {cand}, still waiting at the end {kept})")


# R144-M3-S2a: 旗の門（モデル・effort の指定を、既定の設定が変わらない版でだけ付ける実行時の門）の 1 行。
# env["flagGate"] は office_server.flag_gate_summary() の結果。版は形（x.y.z 風）を通った物だけ・状態は閉じた語の表だけ＝名前・パスは混ざらない
_FG_STATE = {"verified": ("確かめた", "verified"), "blocked": ("旗を止めた", "paused"),
             "unchecked": ("まだ確かめていない", "not checked yet"), "none": ("CLI なし", "no CLI")}
_FG_VERSION = re.compile(r"[0-9][0-9A-Za-z.+-]{0,31}")


def _fg_version(v):
    return v if isinstance(v, str) and _FG_VERSION.fullmatch(v) else ""


def flag_gate_line(fg, lang="ja"):
    """旗の門の 1 行（ja/en）。fg が辞書でなければ None（行を出さない）。"""
    if not isinstance(fg, dict):
        return None
    ja = lang == "ja"
    parts = []
    for kind, label in (("claude", "Claude Code"), ("codex", "Codex")):
        row = fg.get(kind) if isinstance(fg.get(kind), dict) else {}
        state = row.get("state") if isinstance(row.get("state"), str) and row.get("state") in _FG_STATE else "unchecked"
        ver, dev = _fg_version(row.get("version")), _fg_version(row.get("dev"))
        text = f"{label} {ver or '?'} {_FG_STATE[state][0 if ja else 1]}"
        if ver and dev and ver != dev:
            text += f"（開発で確かめた版 {dev} と違う）" if ja else f" (differs from the developer-checked {dev})"
        parts.append(text)
    strict = fg.get("strict") is True
    if ja:
        return "旗の門（モデルと effort の指定）: " + "／".join(parts) + f"・厳しい形 {'オン' if strict else 'オフ'}"
    return "Flag gate (model and effort): " + " / ".join(parts) + f", strict {'on' if strict else 'off'}"


def build(office, env, lang="ja"):
    """診断の文（複数行）。office は office_json() の結果、env は collect_env() の結果。"""
    ja = lang == "ja"
    o = office if isinstance(office, dict) else {}
    app = o.get("app") if isinstance(o.get("app"), dict) else {}
    setup = o.get("setup") if isinstance(o.get("setup"), dict) else {}
    counts = o.get("counts") if isinstance(o.get("counts"), dict) else {}
    sources = o.get("sources") if isinstance(o.get("sources"), dict) else {}
    relay = o.get("relay") if isinstance(o.get("relay"), dict) else None
    roster = o.get("roster") if isinstance(o.get("roster"), list) else []
    employees = o.get("employees") if isinstance(o.get("employees"), list) else []

    def num(v):
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0

    lines = []
    lines.append("AI Office 診断情報（本文・フォルダ名・プロジェクト名は入っていません）" if ja
                 else "AI Office diagnostics (no conversation text, folder or project names)")
    ver = app.get("version") if isinstance(app.get("version"), str) else "?"
    data_v = o.get("v") if isinstance(o.get("v"), int) else "?"
    lines.append((f"版: {ver}（データ v{data_v}）") if ja else f"Version: {ver} (data v{data_v})")
    lines.append(f"Mac: {env.get('os', '?')} / {env.get('arch', '?')} / Python {env.get('python', '?')}")
    hook = _yn(setup.get("hookInstalled"), lang)
    events = _yn(setup.get("eventsWired"), lang)
    approve = _yn(setup.get("approvalWired"), lang)
    lines.append((f"つなぎ: 指示の受け取り={hook} ／ 動きの記録={events} ／ 許可の代理応答={approve}") if ja
                 else f"Wiring: instruction hook={hook} / event log={events} / approval hook={approve}")
    if relay is None:
        lines.append("スマホ中継: 未設定（または今日の記録なし）" if ja else "Phone relay: not set (or no record today)")
    else:
        pct = relay.get("pct")
        pct_s = f"{pct}%" if isinstance(pct, int) and not isinstance(pct, bool) else "?"
        lines.append((f"スマホ中継: 設定あり ／ 今日の使用量 {pct_s}") if ja else f"Phone relay: set / today {pct_s}")
    working, waiting, resting = num(counts.get("working")), num(counts.get("waiting")), num(counts.get("resting"))
    lines.append((f"セッション: {len(employees)}（作業中 {working}・指示待ち {waiting}・休憩 {resting}）／ プロジェクト {len(roster)}")
                 if ja else f"Sessions: {len(employees)} (working {working}, waiting {waiting}, resting {resting}) / projects {len(roster)}")
    cl = sources.get("claude") if isinstance(sources.get("claude"), dict) else {}
    cx = sources.get("codex") if isinstance(sources.get("codex"), dict) else {}
    oc = sources.get("openclaw") if isinstance(sources.get("openclaw"), dict) else {}
    cx_s = (str(num(cx.get("n"))) if cx.get("connected") is True else ("なし" if ja else "none"))
    oc_s = ("あり" if ja else "yes") if oc.get("connected") is True else ("なし" if ja else "none")
    lines.append((f"読み取り元: Claude Code 前面 {num(cl.get('fg'))}・裏 {num(cl.get('bg'))} ／ Codex {cx_s} ／ OpenClaw {oc_s}")
                 if ja else f"Sources: Claude Code fg {num(cl.get('fg'))}, bg {num(cl.get('bg'))} / Codex {cx_s} / OpenClaw {oc_s}")
    env = env if isinstance(env, dict) else {}
    ident = identity_line(env.get("identity"), lang)
    if ident:
        lines.append(ident)
    over = overlay_line(env.get("overlay"), lang)
    if over:
        lines.append(over)
    gate = flag_gate_line(env.get("flagGate"), lang)
    if gate:
        lines.append(gate)
    logs = env.get("logs") if isinstance(env.get("logs"), dict) else {}
    if not logs:
        lines.append("ログ: 見つかりません（開発用の起動など）" if ja else "Logs: not found (e.g. a dev run)")
    for name in _LOG_NAMES:
        s = logs.get(name)
        if not isinstance(s, dict):
            continue
        label = ("本体" if ja else "app") if name.startswith("office") else ("中継の配達員" if ja else "relay agent")
        kinds = _kinds_text(s.get("kinds") or {})
        tail = f"（{kinds}）" if (kinds and ja) else (f" ({kinds})" if kinds else "")
        ws = num(s.get("wsReconnect"))
        # plan.md 追加: 自動で戻る中継の WS 切断は別枠（素の「警告の行」を実際より多く・重く見せない）。
        ws_tail = (f"・自動で戻った切断 {ws} 回" if ja else f", auto-recovered disconnects {ws}") if ws else ""
        lines.append((f"ログ（{label}）: 警告の行 {num(s.get('warn'))}{tail}{ws_tail}") if ja
                     else f"Log ({label}): warning lines {num(s.get('warn'))}{tail}{ws_tail}")
    miss = num(env.get("funnelMiss"))
    if miss:                                  # R142-S1-0 ②: 画面の計器の ask_seen を書けなかった回数（この起動の間・数だけ）
        lines.append((f"画面の計器: 掲示の出現を書けなかった {miss} 件（この起動の間）") if ja
                     else f"Screen meter: {miss} ask-shown records could not be written (since this start)")
    now = env.get("now")
    if isinstance(now, (int, float)):
        lines.append(("作成: " if ja else "Made: ") + time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(now)))
    return "\n".join(lines)
