#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R142-S1-0 ②: 画面の計器の日報（読み取りだけ・本文を出さない）。**終了コードで答える: 0＝進む・1＝止まる・2＝データ不足**
（3＝答えられない＝引数の誤り・集計の失敗。argparse の既定の 2 と例外の 1 を答えと取り違えさせない）。

何のためか: 本家（端末）へ行かずに済むかを、許可・質問・指示・始め方の 4 つの分母を混ぜずに数え、画面の計器（数字キー・返事の所要・
「取り違えた」）が止める印を出していないかを 1 日 1 回答える（計画 ~/.claude/plans/r142-gap.md 3.8・5 節のループ）。

読むもの（読むだけ・書かない・監査の `.1` は 5 MB で回った 1 世代前）:
  <home>/.claude/office_funnel.jsonl              画面の事象（key・click・armed・delay_show・delay_reply・notif_open・misallow）と
                                                  掲示を最初に画面へ返した事象（ask_seen）。世代は 1 本。形の正本= server/office_funnel.py
  <home>/.claude/office_approvals_hook.jsonl(.1)  hook の監査（ev=ask＝掲示・ev=decide＝答えた入口 src と画面の入口の記号 via）
  <home>/.claude/office_events/<日付>.jsonl         hook の記録（SessionStart の startup＝新しく始めた・resume＝続きから開いた）
  <home>/.claude/projects/<dir>/<id>.jsonl        会話の記録（user の行の entrypoint・origin.kind・promptSource だけを見る＝本文は出さない）
  <home>/.claude/office_actions_audit.jsonl       監査（term_open・host_open・term_resume＝アプリから始めた・後の段が書く）

出すもの（件数と記号だけ・本文・コマンド・パス・セッション id・askId は出さない）:
  許可・質問: 分母＝掲示の数（hook の ev=ask・質問は AskUserQuestion と計画の承認）／分子＝Mac の画面で答えた数（decide の src=local・
              入口の記号 via ごと）／在席＝画面へ返したとき Mac に人がいた掲示の数（ask_seen の mac=1）
  指示: 分母＝対話の会話（entrypoint=cli）で人が打った発話（origin.kind=human・promptSource=typed。queued は出どころが分からないので別に）
        ／分子＝アプリから投函した数（R142-S2a が計器を足すまで「未計測」）
  始め方: 分母＝対話の会話の新しい開始（startup）と続きから（resume）／分子＝アプリから起こした・続きから開いた数（term_open＋host_open＋term_resume）
  遅れ: 掲示→最初に画面へ返すまで（ask_seen）・返事の所要（delay_reply）・カードを見てから押すまで（key・click）の度数の枠と p50／p90
止める（1）: 「取り違えた」（misallow）が 1 件／返事の所要の p95 が 100 ms 超（20 件以上）／数字キーで押すまで（key）の最頻の枠が 0.4〜0.8 秒（20 件以上）
データ不足（2）: 止める印が無く、返事の所要と数字キーの押すまでのどちらも 20 件に届かない。または、読んだ時点で計器のファイルが
              固い上限（4 MiB）に達していた（常駐はそれ以上足さない＝落ちた行がありうる・理由 full）
進む（0）: それ以外
答えられない（3）: 計器・監査・hook の記録が在るのに読めない（権限・入出力の失敗・リンク〔ハードリンクも〕・FIFO・大きすぎる＝「無い」と同じにしない）・
                引数の誤り・集計の失敗。会話の記録は 1 本ずつ読み、通常のファイルでない物（リンク・壊れたリンク・FIFO）は開かずに
                読めなかった本数へ数える（答えは変えない）

使い方:
    python3 tools/funnel_report.py                  # 実 HOME の直近 7 日
    python3 tools/funnel_report.py --days 14 --json
    python3 tools/funnel_report.py --home <一時 HOME> --now <epoch>   # テスト
"""
import argparse
import datetime
import importlib.util
import json
import math
import os
import stat
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("office_funnel_for_report", ROOT / "server" / "office_funnel.py")
F = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(F)

MIN_SAMPLES = 20                 # 止める印を判断するのに要る件数（返事の所要・押すまでの秒）
REPLY_P95_MAX = 0.1              # 返事の所要の p95 の上限（秒）
PRESS_PEAK = "0.4-0.8"           # 数字キーで押すまでの、止める山の枠
START_KINDS = ("term_open", "host_open", "term_resume")    # 正本 r142-r144-shared.md 4 節 #22（始め方の分子）
GO, STOP, SHORT, CANNOT = 0, 1, 2, 3
ANSWER = {GO: "進む", STOP: "止まる", SHORT: "データ不足"}


def _num(v):
    """有限の数だけ（bool は除く・巨大な整数は float に直さずに断る＝OverflowError にしない）。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return float(v) if -1e15 < v < 1e15 else None
    return v if isinstance(v, float) and math.isfinite(v) else None


def _jsonl(path):
    """監査・hook の記録の 1 行 1 件の JSON の dict だけ（`.1` を先に・壊れた行は飛ばす）。開き方は計器と同じ（リンク・ハードリンク・
    FIFO を読まない・上限つき）＝無い世代は空・在るのに読めない世代は F.ReadError（答えられない＝3）。"""
    out = []
    for p in (Path(str(path) + ".1"), Path(path)):
        out += F.parse_rows(F.read_bytes(p, F.LOG_READ_MAX), F.LOG_LINE_MAX)
    return out


def _open_regular(p):
    """会話の記録を 1 本開く（リンクを辿らない・FIFO で止まらない・通常のファイルでハードリンクの無い物だけ＝同じ会話を 2 回数えない）。
    開けない・形が違えば None。"""
    try:
        fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            os.close(fd)
            return None
        return os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        return None


def _iso(ts):
    """transcript の timestamp（UTC の ISO）→ epoch 秒（読めなければ None）。"""
    if not isinstance(ts, str):
        return None
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _pct_bin(labels, q):
    """度数の枠の列の分位（最近順位法）→ 枠の記号。空なら None。"""
    if not labels:
        return None
    idx = sorted(F.BINS.index(b) for b in labels)
    return F.BINS[idx[max(0, math.ceil(q * len(idx)) - 1)]]


def _bins(rows, ev):
    return [r["bin"] for r in rows if r.get("ev") == ev and r.get("bin") in F.BINS]


def _transcripts(home, start):
    """main の transcript（subagents の下は除く）のうち、窓の始まりより後に書かれた通常のファイルと、開かずに数えた読めない物の本数
    （lstat で見る＝リンク〔壊れた物も〕・FIFO など通常のファイルでない物と、ハードリンクのある物〔st_nlink が 1 でない＝同じ会話を
    2 回数えうる〕は開かない・見直し 2 回目と 3 回目の low）。"""
    base = Path(home) / ".claude" / "projects"
    try:
        files = list(base.glob("*/*.jsonl"))
    except OSError:
        return [], 0
    out, unreadable = [], 0
    for p in files:
        try:
            st = os.lstat(p)
        except OSError:
            unreadable += 1
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            unreadable += 1
        elif st.st_mtime >= start:
            out.append(p)
    return out, unreadable


def _prompts(home, start, end):
    """対話の会話（entrypoint=cli）で人が打った発話の数（promptSource ごと）。本文は数えない・出さない（鍵だけを見る）。
    リンク・FIFO・読めない会話の記録は飛ばして本数を数える（unreadable）。"""
    counts = {"typed": 0, "queued": 0, "unreadable": 0}
    files, counts["unreadable"] = _transcripts(home, start)
    for p in files:
        f = _open_regular(p)
        if f is None:
            counts["unreadable"] += 1
            continue
        try:
            with f:
                for line in f:                          # 1 行ずつ（大きな会話を丸ごと読まない）
                    if b'"promptSource"' not in line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(r, dict) or r.get("type") != "user" or r.get("isSidechain") or r.get("isMeta"):
                        continue
                    src, origin, ts = r.get("promptSource"), r.get("origin"), _iso(r.get("timestamp"))
                    if (isinstance(src, str) and src in ("typed", "queued") and r.get("entrypoint") == "cli"
                            and isinstance(origin, dict) and origin.get("kind") == "human"
                            and ts is not None and start <= ts <= end):
                        counts[src] += 1
        except OSError:
            counts["unreadable"] += 1
    return counts


def _entrypoint(home, sid):
    """会話の入口（cli＝人が端末で開く対話・sdk-cli＝非対話）。transcript が無い・読めなければ None。先頭 64 行だけ見る。"""
    if not (isinstance(sid, str) and 0 < len(sid) <= 64 and all(c.isalnum() or c in "-_" for c in sid)):
        return None
    for p in (Path(home) / ".claude" / "projects").glob(f"*/{sid}.jsonl"):
        f = _open_regular(p)
        if f is None:
            continue
        try:
            with f:
                for _ in range(64):
                    line = f.readline()
                    if not line:
                        break
                    if b'"entrypoint"' not in line:
                        continue
                    try:
                        ep = json.loads(line).get("entrypoint")
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(ep, str):
                        return ep
        except OSError:
            continue
    return None


def _starts(home, start, end):
    """hook の記録の SessionStart（startup／resume）を、会話の入口で分ける。"""
    counts = {"new": 0, "resume": 0, "nonInteractive": 0, "unknown": 0}
    d = Path(home) / ".claude" / "office_events"
    first = datetime.date.fromtimestamp(start) - datetime.timedelta(days=1)
    day, last = first, datetime.date.fromtimestamp(end)
    while day <= last:
        for r in _jsonl(d / f"{day.isoformat()}.jsonl"):
            ts = _num(r.get("ts"))
            if r.get("ev") != "SessionStart" or r.get("src") not in ("startup", "resume") or ts is None \
                    or not start <= ts <= end:
                continue
            ep = _entrypoint(home, r.get("sid"))
            if ep is None:
                counts["unknown"] += 1
            elif ep != "cli":
                counts["nonInteractive"] += 1
            else:
                counts["new" if r["src"] == "startup" else "resume"] += 1
        day += datetime.timedelta(days=1)
    return counts


def collect(home, days, now):
    """集計（dict・本文と id は入らない）。"""
    days = max(1, days)
    start_day = datetime.date.fromtimestamp(now) - datetime.timedelta(days=days - 1)
    start = datetime.datetime.combine(start_day, datetime.time()).timestamp()
    end = now + 60
    cl = Path(home) / ".claude"

    def inwin(ts):
        return ts is not None and start <= ts <= end

    data = F.read_bytes(F.path_of(home))         # 在るのに読めない（リンク・FIFO・権限・大きすぎる）は F.ReadError（答えられない＝3）
    full = len(data or b"") >= F.MAX_BYTES       # 読んだ時点で固い上限に達していた＝常駐が落とした行がありうる＝「進む」と言わない
    funnel = [r for r in F.parse_rows(data) if r.get("ev") in F.EVENTS and inwin(_num(r.get("ts")))]
    asks, decides = {}, {}
    for r in _jsonl(cl / "office_approvals_hook.jsonl"):
        aid, ts = r.get("askId"), _num(r.get("ts"))
        if not isinstance(aid, str) or ts is None:
            continue
        if r.get("ev") == "ask" and aid not in asks and inwin(ts):
            asks[aid] = r
        elif r.get("ev") == "decide" and aid not in decides:
            decides[aid] = r

    def answers(kind):
        a = [aid for aid, r in asks.items() if (r.get("kind") == "question") == (kind == "question")]
        via = {v: 0 for v in ("none",) + F.APPROVAL_VIA}
        for aid in a:
            d = decides.get(aid)
            if d and d.get("src") == "local":
                v = d.get("via")
                via[v if isinstance(v, str) and v in F.APPROVAL_VIA else "none"] += 1
        seen = [r for r in funnel if r.get("ev") == "ask_seen" and r.get("kind") == kind]
        return {"asks": len(a), "mac": sum(via.values()), "via": via,
                "seen": len(seen), "seenMacActive": sum(1 for r in seen if r.get("mac") == 1)}

    perm, ques = answers("permission"), answers("question")
    prompts = _prompts(home, start, end)
    starts = _starts(home, start, end)
    app_starts = {k: 0 for k in START_KINDS}
    for r in _jsonl(cl / "office_actions_audit.jsonl"):
        ts = _num(r.get("ts")) or _num(r.get("startedAt"))
        if r.get("kind") in START_KINDS and inwin(ts):
            app_starts[r["kind"]] += 1

    count = {ev: sum(1 for r in funnel if r.get("ev") == ev) for ev in F.EVENTS}
    seen_bins, reply_bins = _bins(funnel, "ask_seen"), _bins(funnel, "delay_reply")
    key_bins, click_bins = _bins(funnel, "key"), _bins(funnel, "click")
    hist = {b: key_bins.count(b) for b in F.BINS}
    delays = {
        "show": {"n": len(seen_bins), "p50": _pct_bin(seen_bins, 0.5), "p90": _pct_bin(seen_bins, 0.9)},
        "reply": {"n": len(reply_bins), "p50": _pct_bin(reply_bins, 0.5), "p95": _pct_bin(reply_bins, 0.95)},
        "key": {"n": len(key_bins), "p50": _pct_bin(key_bins, 0.5), "mode": max(hist, key=lambda b: (hist[b], -F.BINS.index(b)))
                if key_bins else None, "hist": hist},
        "click": {"n": len(click_bins), "p50": _pct_bin(click_bins, 0.5)},
    }

    reasons, checked = [], 0
    if count["misallow"]:
        reasons.append("misallow")
    if len(reply_bins) >= MIN_SAMPLES:
        checked += 1
        if F.bin_upper(delays["reply"]["p95"]) > REPLY_P95_MAX:
            reasons.append("reply-p95")
    if len(key_bins) >= MIN_SAMPLES:
        checked += 1
        if hist[PRESS_PEAK] and hist[PRESS_PEAK] == max(hist.values()):
            reasons.append("press-peak")
    short = ([] if checked else ["samples"]) + (["full"] if full else [])
    answer = STOP if reasons else (SHORT if short else GO)
    return {
        "days": days, "from": start_day.isoformat(), "to": datetime.date.fromtimestamp(now).isoformat(),
        "answer": answer, "word": ANSWER[answer], "stop": reasons, "short": short if not reasons else [],
        "checked": checked, "minSamples": MIN_SAMPLES, "full": full,
        "permission": perm, "question": ques,
        "instruction": {"typed": prompts["typed"], "queued": prompts["queued"], "app": None,
                        "unreadableTranscripts": prompts["unreadable"]},
        "start": {"new": starts["new"], "resume": starts["resume"], "nonInteractive": starts["nonInteractive"],
                  "unknown": starts["unknown"], "app": sum(app_starts.values()), "appKinds": app_starts},
        "events": count, "delays": delays,
    }


def _rate(n, d):
    return "-" if not d else f"{100.0 * n / d:.0f}%"


def render(rep):
    p, q, i, s, dl = rep["permission"], rep["question"], rep["instruction"], rep["start"], rep["delays"]
    via = "・".join(f"{k} {v}" for k, v in p["via"].items())
    out = [f"画面の計器（{rep['from']}〜{rep['to']}・{rep['days']} 日・本文なし・数と記号だけ）", "",
           f"許可: 掲示 {p['asks']}・Mac の画面で答えた {p['mac']}（{_rate(p['mac'], p['asks'])}・入口 {via}）"
           f"・画面へ返した {p['seen']}（うち Mac に人がいた {p['seenMacActive']}）",
           f"質問: 掲示 {q['asks']}・Mac の画面で答えた {q['mac']}（{_rate(q['mac'], q['asks'])}）・画面へ返した {q['seen']}",
           f"指示: 対話で人が打った {i['typed']}（ほかに出どころの分からない queued {i['queued']}）・アプリから 未計測（R142-S2a）",
           f"始め方: 対話の新しい開始 {s['new']}・続きから {s['resume']}（非対話 {s['nonInteractive']}・不明 {s['unknown']}）"
           f"・アプリから {s['app']}（{_rate(s['app'], s['new'] + s['resume'])}）", "",
           f"遅れ: 掲示→画面 {dl['show']['n']} 件 p50 {dl['show']['p50'] or '-'} p90 {dl['show']['p90'] or '-'}"
           f"・返事の所要 {dl['reply']['n']} 件 p95 {dl['reply']['p95'] or '-'}"
           f"・数字キーで押すまで {dl['key']['n']} 件 最頻 {dl['key']['mode'] or '-'}・クリックで押すまで {dl['click']['n']} 件",
           "事象: " + "・".join(f"{k} {v}" for k, v in rep["events"].items()), ""]
    if i.get("unreadableTranscripts"):
        out.insert(-1, f"読めなかった会話の記録 {i['unreadableTranscripts']} 本（リンク・FIFO・権限＝数えていない）")
    why = {"misallow": "「取り違えた」の申告がある", "reply-p95": "返事の所要の p95 が 100 ms を超えた",
           "press-peak": "数字キーで押すまでが 0.4〜0.8 秒に山を作った",
           "samples": f"返事の所要と数字キーの押すまでがどちらも {rep['minSamples']} 件に届かない",
           "full": "計器のファイルが上限（4 MiB）に達している＝落ちた行がありうる（常駐を起こし直すと 14 日より古い行を掃除する）"}
    tail = "・".join(why[r] for r in (rep["stop"] or rep["short"])) or "止める印なし"
    out.append(f"答え: {rep['word']}（{tail}）")
    return "\n".join(out)


class _Parser(argparse.ArgumentParser):
    """引数の誤りは 3（argparse の既定の 2 は「データ不足」と紛れる）。"""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: error: {message}\n")


def main(argv=None):
    ap = _Parser(description="画面の計器の日報（終了コード 0＝進む・1＝止まる・2＝データ不足・3＝答えられない）。本文は出さない")
    ap.add_argument("--days", type=int, default=7, help="今日を含む直近 N 日（既定 7）")
    ap.add_argument("--home", default=os.environ.get("OFFICE_HOME") or str(Path.home()),
                    help="~/.claude を持つ HOME（テスト注入・既定は OFFICE_HOME か実 HOME）")
    ap.add_argument("--now", type=float, default=None, help="「今」の epoch 秒（テスト用）")
    ap.add_argument("--json", action="store_true", help="表ではなく JSON で出す")
    a = ap.parse_args(argv)
    try:
        rep = collect(a.home, a.days, a.now if a.now is not None else time.time())
    except F.ReadError as e:                    # 在るのに読めない記録＝「無い」と同じにしない
        print(f"funnel_report: 記録を読めませんでした（{e}）＝答えられない", file=sys.stderr)
        return CANNOT
    except Exception as e:                      # noqa: BLE001 - 落ちた回を「止まる」（1）と取り違えさせない
        print(f"funnel_report: 集計できませんでした（{type(e).__name__}）", file=sys.stderr)
        return CANNOT
    print(json.dumps(rep, ensure_ascii=False, indent=1) if a.json else render(rep))
    return rep["answer"]


if __name__ == "__main__":
    sys.exit(main())
