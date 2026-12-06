#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R143 ボスの数え（読むだけ・件数と形だけ）。

  --finished-check  「返事待ち（finished）」の定義の確かめ（R143-S0-a の A1・毎日 1 回・3 日）。
                    終了コード: 0＝進む／1＝止まる／2＝データ不足（7 節の確かめの決まり）。
  --night-replay    夜の名簿の再現（独立の正解・R143-S1a-3 の tick が ~/.claude/office_boss/stats.jsonl に書いた replay の行）を
                    晩ごとに足して、直近 3 晩で 90% 以上かを答える（S2a の前の関所）。終了コード: 0＝進む／1＝止まる／2＝データ不足。
  --bench           100 万行の合成 DB で finished_json の時間の参考値（一時フォルダだけ・試験では回さない・落とさない）。
  --proposals       A7（R143-S2a）: 直近 7 日（--days）の会話の最後の返事で、AI なしの提案の回収が当たる割合（件数だけ）。
                    提案ブロック率（①見出しで行を拾えた）35% 以上 ∧ 推し行率（②行頭 24 字に推しの語）25% 以上を、人が動かした
                    会話の返事で見る。終了コード: 0＝進む／1＝止まる／2＝データ不足（返事が 20 本未満）／3＝判定できない（設定が
                    読めない＝「ボスに読ませない」の有無が分からない＝数えない）。画面と同じく、ボスに読ませないフォルダの会話は
                    返事を読む前に外す（フォルダの印＝office_timeline.transcript_folders）。設定のファイルは daemon と同じ決まり
                    （OFFICE_CONFIG → OFFICE_DATA → 常駐の置き場 → リポジトリの根）。拾い方の正本は `server/office_boss.proposal_marks`・
                    返事の読み手は `office_timeline.last_reply_text`（同じ関数を使う）。

定義の正本は `server/office_timeline.finished_json`（このツールは同じ関数と同じ 2 段の読み手を使う＝定義を書き写さない）。
--finished-check が並べる物:
  ① 3 つの規則の件数（旧＝最後が idle_prompt でその直前が Stop／畳んだ＝続く idle_prompt を 1 つに／新＝idle_prompt を
     読み飛ばし最後が Stop・90 秒静か）を、朝 06:00 の時点（--at）と今で。人が動かした会話だけ・入口（cli／sdk-cli）と
     名簿の窓の外（Stop が 3 時間より前）の内訳つき。
  ② 独立の正解（夜の名簿の再現）＝--night-replay と同じ数え（nightReplay・控えがまだ無ければデータ不足。今日の判定には入れない）。
  ③ 名簿（本番の GET /api/office・POST しない）との突き合わせ・名簿に居ない候補の内訳（会話ファイルが無い／人が動かして
     いない／窓の内側なのに名簿に無い／窓の外）・取りこぼし（名簿は返事待ちなのにタイムラインの規則が拾わない・旧い規則は
     拾うのに新しい規則が拾わない）の理由・「24 時間の証拠はあり／最後のターンには無い」の割合（ターンの定義は finished_json の
     evidenceInTurn＝R143-S1a-2）・「人が動かしていない」の混入
     （返事待ちのうち、人の印の行がどれも promptSource を持たない＝会話を開く自動化と同じ形の会話の割合＝上からの見積り）。
今日の判定（終了コード）: sdk-cli の人が動かした会話の取りこぼし 0 ∧ 理由の分からない取りこぼし 0 ∧ 混入 10% 以下 → 0。
3 日分の判定（go）は呼び手が結果のファイルに書く（このツールは 1 日分＝go は常に null）。

読むだけ: タイムラインの DB は mode=ro の URI（office_timeline._reader）・会話ファイルは構造の印だけ（本文を取り出さない）・
本番には GET だけ。何も書かない（結果は標準出力）。出力に sid・名前・パス・本文を出さない。

使い方:
    python3 tools/boss_stats.py --finished-check            # 本番（$HOME・名簿は 127.0.0.1:4780）
    python3 tools/boss_stats.py --finished-check --json     # JSON だけ
    OFFICE_HOME=<一時 HOME> python3 tools/boss_stats.py --finished-check --no-roster --now <epoch>   # 試験
    python3 tools/boss_stats.py --night-replay              # 夜の名簿の再現（3 晩で 90% 以上か）
    python3 tools/boss_stats.py --bench                     # 100 万行の参考値（一時フォルダ）
    python3 tools/boss_stats.py --proposals                 # A7: 提案ブロック率・推し行率（件数と割合だけ）
"""
import argparse
from contextlib import closing
from datetime import datetime, time as dtime, timedelta
import json
import os
from pathlib import Path
import random
import stat
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
import office_timeline as tl  # noqa: E402
import office_boss as boss  # noqa: E402  （import では何も作らない＝G2）

EXIT = {"go": 0, "stop": 1, "short": 2, "unknown": 3}
SHOW_WINDOW = float(os.environ.get("OFFICE_SHOW_WINDOW", 3 * 3600))   # 名簿の窓（office_server.SHOW_WINDOW と同じ）
MIX_MAX = 0.10                       # 「人が動かしていない」の混入の上限
EXPLAINED = frozenset({"quiet", "active", "started"})   # 取りこぼしの理由のうち説明できる物（静けさ待ち・Stop の後の事象・再開）
ENTRIES = ("cli", "sdk-cli")
NIGHT_NEED = 3                       # 夜の名簿の再現を見る晩の数（R143 の計画 §4 S1a の完了条件 7）
NIGHT_MIN = 0.90                     # 再現の下限（3 晩を足した 再現／対象）
NIGHT_SHIFT = 6 * 3600               # 晩の区切り: 控えの時刻から 6 時間引いた日付＝22 時の控えと翌 2 時の控えが同じ晩になる
NIGHT_READ_MAX = 4 << 20             # stats.jsonl を読む上限
NIGHT_KEYS = ("n", "eligible", "reproduced", "changed", "notHuman", "unknown")
NIGHT_WHY = frozenset({"timeline-off", "no-hook", "db-busy", "error"})   # 数えられなかった回の理由（office_boss.FIN_WHY と同じ閉じた語・ほかは error）
PROPOSAL_DAYS = 7                    # A7: 数える会話の古さ（会話ファイルの更新が直近この日数）
PROPOSAL_NEED = 20                   # 数える返事（人が動かした会話）の下限＝これ未満はデータ不足
PROPOSAL_BLOCK_MIN = 0.35            # 提案ブロック率の基準（計画の S2a の完了条件 5）
PROPOSAL_REC_MIN = 0.25              # 推し行率の基準
_INSERT = """INSERT INTO events(ts,day,sid,vendor,ev,tool,tgt,kind,nt,sub,task,ok)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""


def _iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _bump(counter, key, n=1):
    counter[key] = counter.get(key, 0) + n


def latest_clock(now, hhmm):
    """now 以前でいちばん新しい hh:mm（ローカル）。"""
    hour, minute = hhmm
    day = datetime.fromtimestamp(now).date()
    at = datetime.combine(day, dtime(hour, minute)).timestamp()
    return at if at <= now else datetime.combine(day - timedelta(days=1), dtime(hour, minute)).timestamp()


def fetch_roster(port, timeout=10.0):
    """本番の名簿（GET /api/office の employees[]）。GET だけ・プロキシを通さない。取れなければ None。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/office", headers={"X-Office-Local": "1"})
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.load(response)
    except (OSError, ValueError):
        return None
    rows = data.get("employees") if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else None


def scan(home, at, window_h, extra=()):
    """2 段の読み手（finished_json と同じ）で候補と規則の材料を読み、会話ファイルの印を付ける。"""
    started = time.perf_counter()
    with closing(tl._reader(home)) as db:
        records, capped = tl._finished_scan(db, at, window_h * 3600.0, extra)
    marks = tl._human_marks(home, records)
    return records, capped, marks, time.perf_counter() - started


def _claude(record):
    return record["vendor"] in ("", "claude")


def _entry(mark):
    return mark["entrypoint"] if mark["entrypoint"] in ENTRIES else "other"


def rule_counts(records, marks, at):
    """3 つの規則の件数（人が動かした Claude の会話だけ）。outside＝Stop が名簿の窓（3 時間）より前。"""
    out = {rule: {"all": 0, "outside": 0, "cli": 0, "sdk-cli": 0, "other": 0} for rule in ("old", "folded", "new")}
    for sid, record in records.items():
        mark = marks.get(sid)
        if not mark or not mark["human"] or not _claude(record):
            continue
        outside = record["foundAt"] is not None and at - record["foundAt"] >= SHOW_WINDOW
        hits = {"old": record["old"], "folded": record["folded"], "new": record["verdict"] == "finished"}
        for rule, hit in hits.items():
            if hit:
                counts = out[rule]
                counts["all"] += 1
                counts["outside"] += outside
                counts[_entry(mark)] += 1
    return out


def funnel(records, marks):
    """窓の中に Stop のある会話の内訳（Claude でない／会話ファイルが無い／人の印が無い／人）。"""
    out = {"stopSessions": 0, "notClaude": 0, "noTranscript": 0, "notHuman": 0, "human": 0, "verdicts": {}}
    for sid, record in records.items():
        if record["stop"] is None:
            continue
        out["stopSessions"] += 1
        mark = marks.get(sid)
        if not _claude(record):
            out["notClaude"] += 1
        elif mark is None:
            out["noTranscript"] += 1
        elif not mark["human"]:
            out["notHuman"] += 1
        else:
            out["human"] += 1
            _bump(out["verdicts"], record["verdict"])
    return out


def _roster_reason(row):
    if row.get("state") == "working":
        return "working"
    for key in ("ask", "question", "approvalMin", "err"):
        if row.get(key):
            return key
    return "kind:" + str(row.get("kind") or "-")[:12]


def roster_compare(records, marks, roster):
    """名簿に居る人（Claude・人が動かした会話）の返事待ちを、名簿の側とタイムラインの規則の側で突き合わせる。
    返す: (数, 取りこぼし {sid: (出どころ, 入口, 理由)})。名簿は返事待ちなのにタイムラインが SessionEnd／StopFailure
    の人は名簿が古い側（finished_json は入れない）＝取りこぼしに数えない。"""
    out = {"claude": len(roster), "noTranscript": 0, "notHuman": 0, "human": 0, "rosterFinished": 0,
           "timelineFinished": 0, "both": 0, "rosterOnly": 0, "timelineOnly": 0,
           "rosterOnlyWhy": {}, "timelineOnlyWhy": {}}
    misses = {}
    for sid, row in roster.items():
        mark = marks.get(sid)
        if mark is None:
            out["noTranscript"] += 1
            continue
        if not mark["human"]:
            out["notHuman"] += 1
            continue
        out["human"] += 1
        verdict = (records.get(sid) or {}).get("verdict", "undetermined")
        by_roster, by_timeline = tl.roster_finished(row), verdict == "finished"
        out["rosterFinished"] += by_roster
        out["timelineFinished"] += by_timeline
        if by_roster and by_timeline:
            out["both"] += 1
        elif by_roster:
            out["rosterOnly"] += 1
            _bump(out["rosterOnlyWhy"], verdict)
            if verdict not in ("ended", "stopped"):
                misses[sid] = ("roster", _entry(mark), verdict)
        elif by_timeline:
            out["timelineOnly"] += 1
            _bump(out["timelineOnlyWhy"], _roster_reason(row))
    return out, misses


def outside_roster(records, marks, roster, now):
    """タイムラインの規則では返事待ちだが名簿に居ない候補を、名簿に出ない理由で分ける。"""
    out = {"total": 0, "noTranscript": 0, "notHuman": 0, "inWindowAbsent": 0, "outsideWindow": 0}
    for sid, record in records.items():
        if sid in roster or record["verdict"] != "finished" or not _claude(record):
            continue
        out["total"] += 1
        mark = marks.get(sid)
        if mark is None:
            out["noTranscript"] += 1
        elif not mark["human"]:
            out["notHuman"] += 1
        elif now - record["last"] < SHOW_WINDOW:
            out["inWindowAbsent"] += 1
        else:
            out["outsideWindow"] += 1
    return out


def old_not_new(records, marks, label):
    """旧い規則（旧・畳んだ）は返事待ちと言うのに新しい規則が言わない会話（人・Claude）。"""
    out = {}
    for sid, record in records.items():
        mark = marks.get(sid)
        if mark and mark["human"] and _claude(record) and (record["old"] or record["folded"]) \
                and record["verdict"] != "finished":
            out[sid] = (label, _entry(mark), record["verdict"])
    return out


def evidence_turns(items):
    """24 時間の証拠（行の札）はあるのに、最後のターンの中には無い（読めないも含む）割合。ターンの定義は
    finished_json の evidenceInTurn（office_timeline._FIN_TURN・R143-S1a-2＝ボスのまとめと同じ 1 本・ここで書き写さない）。"""
    out = {"items": len(items), "with24h": 0, "lastTurnNone": 0, "ratio": None}
    for item in items:
        if item["evidence"] is None:
            continue
        out["with24h"] += 1
        if item.get("evidenceInTurn") is not True:
            out["lastTurnNone"] += 1
    if out["with24h"]:
        out["ratio"] = round(out["lastTurnNone"] / out["with24h"], 3)
    return out


def prompt_sources(path):
    """人の印の行（origin.kind=human）のうち promptSource を持つ行・持たない行の数（本文は取り出さない）。"""
    with_source = without = read = 0
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    with open(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return None
        while read < tl.HUMAN_SCAN_MAX:
            line = stream.readline(tl._HUMAN_LINE_MAX)
            if not line:
                break
            read += len(line)
            if b'"origin"' not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            origin = row.get("origin") if isinstance(row, dict) else None
            if isinstance(origin, dict) and origin.get("kind") == "human":
                if isinstance(row.get("promptSource"), str) and row["promptSource"]:
                    with_source += 1
                else:
                    without += 1
    return with_source, without


def mix(home, sids):
    """返事待ちのうち「人が動かしていない」疑いの割合（人の印の行がどれも promptSource を持たない会話）。"""
    out = {"items": 0, "suspect": 0, "unreadable": 0, "ratio": None}
    dirs = tl._project_dirs(home)
    for sid in sids:
        out["items"] += 1
        path, _ = tl._transcript_path(dirs, sid)
        try:
            counts = prompt_sources(path) if path else None
        except OSError:
            counts = None
        if counts is None:
            out["unreadable"] += 1
        elif counts[0] == 0:
            out["suspect"] += 1
    if out["items"]:
        out["ratio"] = round(out["suspect"] / out["items"], 3)
    return out


def _stats_rows(home):
    """ボスの stats.jsonl の行（dict だけ）。リンク・FIFO・大きすぎる物は読まない＝None（読めない）。無ければ []。"""
    path = Path(home) / ".claude" / "office_boss" / "stats.jsonl"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return []
    except OSError:
        return None
    with open(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > NIGHT_READ_MAX:
            return None
        raw = stream.read(NIGHT_READ_MAX + 1)
    rows = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def night_replay(home, now, need=NIGHT_NEED, minimum=NIGHT_MIN):
    """夜の名簿の再現を晩ごとに足す。返す: (結果の dict, 終了コード)。出すのは数と日付だけ（会話の印は出さない）。
    数える行＝ev が replay・ok が真・控えの時刻 at が now 以前。対象（eligible）が 1 以上あった晩だけを「見た晩」に数え、
    新しい方から need 晩を足して 再現／対象 が minimum 以上なら進む。見た晩が need に満たなければデータ不足。"""
    report = {"id": "R143-A1-night", "at": _iso(now), "need": need, "min": minimum, "nights": [], "eligible": 0,
              "reproduced": 0, "ratio": None, "failed": {}, "snapshots": 0, "result": "", "exit": EXIT["short"]}
    rows = _stats_rows(home)
    if rows is None:
        report["result"] = "データ不足（控えのファイルが読めない）"
        return report, EXIT["short"]
    by_night = {}
    for row in rows:
        at = row.get("at")
        if row.get("ev") == "night" and isinstance(row.get("ts"), (int, float)) and row["ts"] <= now:
            report["snapshots"] += 1
        if row.get("ev") != "replay" or isinstance(at, bool) or not isinstance(at, (int, float)) or at > now:
            continue
        if row.get("ok") is not True:
            why = row.get("why")
            _bump(report["failed"], why if isinstance(why, str) and why in NIGHT_WHY else "error")
            continue
        night = by_night.setdefault(datetime.fromtimestamp(at - NIGHT_SHIFT).date().isoformat(),
                                    {"rows": 0, **{key: 0 for key in NIGHT_KEYS}})
        night["rows"] += 1
        for key in NIGHT_KEYS:
            value = row.get(key)
            if type(value) is int and value >= 0:
                night[key] += value
    seen = [(day, night) for day, night in sorted(by_night.items(), reverse=True) if night["eligible"] > 0]
    for day, night in seen[:need]:
        report["nights"].append({"night": day, **night, "ratio": round(night["reproduced"] / night["eligible"], 3)})
        report["eligible"] += night["eligible"]
        report["reproduced"] += night["reproduced"]
    report["emptyNights"] = sum(1 for night in by_night.values() if night["eligible"] == 0)
    if len(report["nights"]) < need:
        report["result"] = f"データ不足（対象のあった晩が {len(report['nights'])}／{need}）"
        return report, EXIT["short"]
    report["ratio"] = round(report["reproduced"] / report["eligible"], 3)
    go = report["reproduced"] >= minimum * report["eligible"]
    report["result"] = "進む" if go else "止まる"
    report["exit"] = EXIT["go"] if go else EXIT["stop"]
    return report, report["exit"]


def _print_night(report):
    print(f"R143 夜の名簿の再現（{report['at']}）: {report['result']}（終了 {report['exit']}）")
    for night in report["nights"]:
        print(f"  {night['night']} の晩: 対象 {night['eligible']}・再現 {night['reproduced']}（{night['ratio']:.0%}）・"
              f"その後に動いた {night['changed']}・人が動かしていない {night['notHuman']}・結び付かない {night['unknown']}")
    if report["ratio"] is not None:
        print(f"  {len(report['nights'])} 晩の計: 対象 {report['eligible']}・再現 {report['reproduced']}"
              f"（{report['ratio']:.1%}・下限 {report['min']:.0%}）")
    print(f"  夜の控え {report['snapshots']} 行・対象 0 の晩 {report.get('emptyNights', 0)}・数えられなかった回 {report['failed']}")


def finished_check(home, now, at, window_h, roster_rows, roster_wanted):
    """1 日分の数え。返す: (結果の dict, 終了コード)。"""
    base = tl.finished_json(home, now, window_h)
    report = {"id": "R143-A1", "go": None, "why": "", "at": _iso(now), "home": "env" if os.environ.get("OFFICE_HOME")
              else "real", "today": None, "rules": None, "rulesNow": None, "funnel": None, "roster": None,
              "outsideRoster": None, "misses": None, "evidence": None, "mix": None,
              "nightReplay": None, "perf": None}
    if not base["ok"]:
        report["why"] = f"タイムラインが読めない（{base['why']}）"
        report["today"] = {"exit": EXIT["short"], "result": "データ不足", "checks": {}}
        return report, EXIT["short"]
    roster = tl._fin_roster(roster_rows) if roster_rows is not None else {}
    records_at, _, marks_at, _ = scan(home, at, window_h)
    records, capped, marks, seconds = scan(home, now, window_h, list(roster))
    report["rules"] = {"at": _iso(at), **rule_counts(records_at, marks_at, at)}
    report["rulesNow"] = {"at": _iso(now), **rule_counts(records, marks, now)}
    report["funnel"] = funnel(records, marks)
    report["perf"] = {"scanSec": round(seconds, 3), "candidates": sum(r["stop"] is not None for r in records.values()),
                      "capped": capped, "walkRowsMax": max((r["rows"] for r in records.values()), default=0)}
    misses = {**old_not_new(records_at, marks_at, "old-rule@at"), **old_not_new(records, marks, "old-rule@now")}
    if roster_rows is not None:
        report["roster"], roster_misses = roster_compare(records, marks, roster)
        misses.update(roster_misses)
        report["outsideRoster"] = outside_roster(records, marks, roster, now)
    else:
        report["roster"] = {"skipped": True, "reason": "名簿を読まない（--no-roster）" if not roster_wanted
                            else "名簿が取れない（本番の daemon・ポート）"}
    summary = {"total": len(misses), "sdkCli": 0, "unexplained": 0, "bySource": {}, "byReason": {}, "byEntry": {}}
    for source, entry, reason in misses.values():
        _bump(summary["bySource"], source.split("@")[0])
        _bump(summary["byReason"], reason)
        _bump(summary["byEntry"], entry)
        summary["sdkCli"] += entry == "sdk-cli"
        summary["unexplained"] += reason not in EXPLAINED
    report["misses"] = summary
    final = tl.finished_json(home, now, window_h, employees=roster_rows) if roster_rows is not None else base
    at_items = tl.finished_json(home, at, window_h)
    report["evidence"] = evidence_turns(final["items"])
    report["mix"] = mix(home, sorted({item["sid"] for item in final["items"] + at_items["items"]}))
    report["nightReplay"] = night_replay(home, now)[0]        # 独立の正解（3 晩の関所・今日の判定には入れない＝S0-a を塞がない）
    humans = sum(report["rules"][rule]["all"] + report["rulesNow"][rule]["all"] for rule in ("old", "folded", "new"))
    checks = {"sdkCliMisses": summary["sdkCli"], "unexplainedMisses": summary["unexplained"],
              "mixRatio": report["mix"]["ratio"], "mixMax": MIX_MAX}
    if roster_wanted and roster_rows is None:
        code, result = EXIT["short"], "データ不足（名簿が取れない）"
    elif humans == 0 and not (report["roster"] or {}).get("rosterFinished"):
        code, result = EXIT["short"], "データ不足（人が動かした返事待ちの候補が 0）"
    elif summary["sdkCli"] or summary["unexplained"] or (report["mix"]["ratio"] or 0) > MIX_MAX:
        code, result = EXIT["stop"], "止まる"
    else:
        code, result = EXIT["go"], "進む"
    report["today"] = {"exit": code, "result": result, "checks": checks}
    new, old, folded = (report["rules"][rule]["all"] for rule in ("new", "old", "folded"))
    agree = report["roster"].get("both") if isinstance(report["roster"], dict) else None
    report["why"] = (f"1 日分（3 日そろうまで go は null）。{_iso(at)[11:16]} の時点で新 {new}・旧 {old}・畳んだ {folded}。"
                     f"名簿と一致 {agree if agree is not None else '—'}／名簿の返事待ち "
                     f"{report['roster'].get('rosterFinished', '—')}。取りこぼし {summary['total']}"
                     f"（sdk-cli {summary['sdkCli']}・理由の分からない物 {summary['unexplained']}）・"
                     f"混入 {report['mix']['suspect']}/{report['mix']['items']}。今日の判定: {result}")
    return report, code


def _print_human(report):
    print(f"R143-A1 返事待ちの数え（{report['at']}）: {report['today']['result']}（終了 {report['today']['exit']}）")
    for key in ("rules", "rulesNow"):
        block = report.get(key)
        if block:
            print(f"  規則（{block['at']}）: " + "／".join(
                f"{rule} {block[rule]['all']}（窓の外 {block[rule]['outside']}・cli {block[rule]['cli']}・"
                f"sdk-cli {block[rule]['sdk-cli']}）" for rule in ("old", "folded", "new")))
    for key in ("funnel", "roster", "outsideRoster", "misses", "evidence", "mix", "perf"):
        if report.get(key) is not None:
            print(f"  {key}: {json.dumps(report[key], ensure_ascii=False, sort_keys=True)}")


def _uuid(n):
    return f"00000000-0000-4000-8000-{n:012d}"


def bench(rows=1_000_000, per_day=60, days=90, window_h=tl.FIN_WINDOW_H):
    """一時フォルダに rows 行の合成 DB（days 日・1 日 per_day 本の会話）を作り、finished_json の時間を測る（参考値）。"""
    rng = random.Random(143)
    now = time.time()
    sessions = per_day * days
    per = max(4, rows // sessions)
    out = {"rows": 0, "sessions": sessions, "window_h": window_h}
    with tempfile.TemporaryDirectory(prefix="boss_bench_") as tmp:
        home = Path(tmp)
        (home / ".claude" / "office_events").mkdir(parents=True)
        projects = home / ".claude" / "projects" / "-bench"
        projects.mkdir(parents=True)
        started = time.perf_counter()
        with closing(tl._connect(home / tl.DB_FILE)) as db, db:
            batch = []
            for k in range(sessions):
                sid = _uuid(k)
                start = now - rng.random() * days * 86400
                span = rng.random() * 6 * 3600
                stop = min(now, start + span)
                for j in range(per - 2):
                    ts = start + (stop - start) * j / per
                    batch.append((ts, tl._day(ts), sid, "claude", "PostToolUse" if j % 2 else "PreToolUse",
                                  "", "", "", "", "", "", 1))
                batch.append((stop, tl._day(stop), sid, "claude", "Stop", "", "", "", "", "", "", 1))
                if k % 2 and stop + 60 <= now:
                    batch.append((stop + 60, tl._day(stop + 60), sid, "claude", "Notification", "", "", "",
                                  "idle_prompt", "", "", 1))
                if now - stop <= window_h * 3600:
                    origin = ',"origin":{"kind":"human"},"promptSource":"typed"' if k % 3 else ""
                    (projects / f"{sid}.jsonl").write_text(
                        '{"type":"summary"}\n{"type":"user"%s,"entrypoint":"cli","cwd":"/bench"}\n' % origin,
                        encoding="utf-8")
                if len(batch) >= 50000:
                    db.executemany(_INSERT, batch)
                    out["rows"] += len(batch)
                    batch.clear()
            db.executemany(_INSERT, batch)
            out["rows"] += len(batch)
        out["buildSec"] = round(time.perf_counter() - started, 2)
        tl._MARKS.clear()
        for label in ("coldSec", "warmSec"):
            started = time.perf_counter()
            result = tl.finished_json(home, now, window_h)
            out[label] = round(time.perf_counter() - started, 4)
        out["items"], out["why"] = len(result["items"]), result["why"]
        with closing(tl._reader(home)) as db:
            started = time.perf_counter()
            records, capped = tl._finished_scan(db, now, window_h * 3600.0)
            out["scanSec"] = round(time.perf_counter() - started, 4)
            out["candidates"], out["capped"] = len(records), capped
            started = time.perf_counter()
            full = sum(1 for _ in tl._tuples(db, "SELECT sid, ev, ts FROM events ORDER BY sid, ts"))
            out["fullScanSec"] = round(time.perf_counter() - started, 3)     # 1 本で全行を sid,ts 順に読む形（使わない形）
            out["fullScanRows"] = full
    return out


def _config_file(home):
    """daemon と同じ設定のファイル → (道筋, どこから)。office_server.config_file（OFFICE_CONFIG → OFFICE_DATA/office_config.json →
    リポジトリの根）と officectl.sh の常駐の決まり（launchd の plist がある Mac は常駐の置き場の data）。"""
    if os.environ.get("OFFICE_CONFIG"):
        return Path(os.environ["OFFICE_CONFIG"]), "OFFICE_CONFIG"
    if os.environ.get("OFFICE_DATA"):
        return Path(os.environ["OFFICE_DATA"]) / "office_config.json", "OFFICE_DATA"
    installed = Path(home) / "Library" / "Application Support" / "AIOffice" / "data" / "office_config.json"
    if (Path(home) / "Library" / "LaunchAgents" / "com.senao.aioffice.plist").is_file() and installed.is_file():
        return installed, "installed"
    return ROOT / "office_config.json", "repo"


def _exclusions(path):
    """「ボスに読ませない」フォルダの印の集合（画面と同じ読み方＝office_boss._excluded_projects）。ファイルが無いときだけ空・
    読めない（権限・入出力）・壊れている（JSON・根が辞書でない・UTF-8 でない）ときは None（判定できない）。"""
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        return None
    return boss._excluded_projects(config.get("boss")) if isinstance(config, dict) else None


def proposal_counts(home, now, days=PROPOSAL_DAYS):
    """A7（R143-S2a）: 基準の時刻 now から days 日前までに書かれた会話ファイル（更新が now より後の物は数えない・~/.claude/projects の
    直下のフォルダの <id>.jsonl・サブエージェントの記録は数えない）の最後の返事（office_timeline.last_reply_text＝ボスの画面と同じ
    読み手）を office_boss.proposal_marks（同じ拾い方）で数える。人が動かした会話（origin.kind=human の印）とすべての会話を分ける。
    出すのは数と割合だけ（本文・名前・パス・会話の id は出さない・何も書かない）。合否は丸める前の件数と分母で決める（率の丸めは
    表示だけ）。画面と同じく、ボスに読ませないフォルダの会話は返事を読む前に外す（excluded に数だけ）・設定が読めなければ
    数えずに「判定できない」（終了 3）。返す: (報告, 終了コード)。"""
    start = now - days * 86400
    path, source = _config_file(home)
    skip = _exclusions(path)
    out = {"id": "R143-A7", "days": days, "at": _iso(now), "files": 0, "unreadable": 0, "excluded": 0, "configFrom": source}
    groups = {key: {"replies": 0, "block": 0, "rec": 0, "shown": 0} for key in ("human", "all")}
    if skip is None:
        for group in groups.values():
            group.update(blockRate=None, recRate=None, shownRate=None)
        out.update(groups, go=None, today={"exit": EXIT["unknown"], "result": "判定できない（設定が読めない＝ボスに読ませない"
                                                                               "フォルダが分からないので数えない）",
                                           "blockMin": PROPOSAL_BLOCK_MIN, "recMin": PROPOSAL_REC_MIN, "need": PROPOSAL_NEED})
        return out, EXIT["unknown"]
    for directory in tl._project_dirs(home):
        try:
            with os.scandir(directory) as entries:
                names = sorted(entry.path for entry in entries if entry.name.endswith(".jsonl"))
        except OSError:
            out["unreadable"] += 1
            continue
        for path in names:
            try:
                info = os.lstat(path)
            except OSError:
                out["unreadable"] += 1
                continue
            if not stat.S_ISREG(info.st_mode) or not start <= info.st_mtime <= now:   # 基準の時刻（--now）より後の会話は数えない
                continue
            out["files"] += 1
            try:
                mark = tl._read_marks(path)
                folders = tl.transcript_folders(path, mark)
                if skip and (not folders or folders & skip):   # 画面と同じ: 返事を読む前に外す（分からない会話も除外があれば外す）
                    out["excluded"] += 1
                    continue
                text = tl.last_reply_text(path)
            except OSError:
                out["unreadable"] += 1
                continue
            if text is None:
                continue
            got = boss.proposal_marks(text)
            for key in ("all", "human") if mark and mark["human"] else ("all",):
                group = groups[key]
                group["replies"] += 1
                group["block"] += got["block"]
                group["rec"] += got["rec"]
                group["shown"] += bool(got["items"])
    for group in groups.values():
        n = group["replies"]
        for key, rate in (("block", "blockRate"), ("rec", "recRate"), ("shown", "shownRate")):
            group[rate] = round(group[key] / n, 3) if n else None
    out.update(groups)
    human = groups["human"]
    if human["replies"] < PROPOSAL_NEED:
        code, result = EXIT["short"], f"データ不足（人が動かした会話の返事が {human['replies']} 本＜{PROPOSAL_NEED}）"
    elif (human["block"] / human["replies"] >= PROPOSAL_BLOCK_MIN          # 合否は丸める前の件数と分母で（丸めは表示だけ）
          and human["rec"] / human["replies"] >= PROPOSAL_REC_MIN):
        code, result = EXIT["go"], "進む"
    else:
        code, result = EXIT["stop"], "止まる"
    out["go"] = None if code == EXIT["short"] else code == EXIT["go"]
    out["today"] = {"exit": code, "result": result, "blockMin": PROPOSAL_BLOCK_MIN, "recMin": PROPOSAL_REC_MIN,
                    "need": PROPOSAL_NEED}
    return out, code


def _print_proposals(report):
    human, every = report["human"], report["all"]
    pct = lambda v: "—" if v is None else f"{v * 100:.1f}%"  # noqa: E731
    print(f"R143-A7 提案の回収（{report['at']}・直近 {report['days']} 日・会話 {report['files']} 本・ボスに読ませない "
          f"{report['excluded']} 本・設定は {report['configFrom']}）: {report['today']['result']}（終了 {report['today']['exit']}）")
    print(f"  人が動かした会話の返事 {human['replies']} 本: 提案ブロック {human['block']}（{pct(human['blockRate'])}・基準 "
          f"{pct(PROPOSAL_BLOCK_MIN)}）・推しの行 {human['rec']}（{pct(human['recRate'])}・基準 {pct(PROPOSAL_REC_MIN)}）・"
          f"行を出せた {human['shown']}（{pct(human['shownRate'])}）")
    print(f"  すべての会話の返事 {every['replies']} 本: 提案ブロック {pct(every['blockRate'])}・推しの行 {pct(every['recRate'])}・"
          f"行を出せた {pct(every['shownRate'])}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="R143 ボスの数え（読むだけ・件数と形だけ）")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--finished-check", action="store_true", help="返事待ちの定義の確かめ（A1・終了コードで答える）")
    mode.add_argument("--night-replay", action="store_true", help="夜の名簿の再現（3 晩で 90% 以上か・終了コードで答える）")
    mode.add_argument("--bench", action="store_true", help="100 万行の合成 DB で時間の参考値（一時フォルダ）")
    mode.add_argument("--proposals", action="store_true",
                      help="A7: 最後の返事で AI なしの提案の回収が当たる割合（件数だけ・終了コードで答える）")
    ap.add_argument("--days", type=int, default=PROPOSAL_DAYS, help="--proposals で数える会話の古さ（日）")
    ap.add_argument("--at", default="06:00", help="規則の件数を並べる時刻（ローカル hh:mm・既定 06:00）")
    ap.add_argument("--now", type=float, default=None, help="今の時刻（epoch 秒・試験用）")
    ap.add_argument("--window-h", type=float, default=tl.FIN_WINDOW_H, help="Stop を探す窓（時間）")
    ap.add_argument("--port", type=int, default=4780, help="名簿を読むポート（GET /api/office だけ）")
    ap.add_argument("--no-roster", action="store_true", help="名簿を読まない（突き合わせを省く）")
    ap.add_argument("--rows", type=int, default=1_000_000, help="--bench の行数")
    ap.add_argument("--json", action="store_true", help="JSON だけを出す")
    args = ap.parse_args(argv)
    if args.bench:
        print(json.dumps(bench(args.rows), ensure_ascii=False, sort_keys=True))
        return 0
    try:
        hour, minute = (int(part) for part in args.at.split(":"))
        dtime(hour, minute)
    except ValueError:
        ap.error("--at は hh:mm")
    home = os.environ.get("OFFICE_HOME") or os.path.expanduser("~")
    now = time.time() if args.now is None else args.now
    if args.proposals:
        if not 0 < args.days <= 60:
            ap.error("--days は 1〜60")
        report, code = proposal_counts(home, now, args.days)
        if not args.json:
            _print_proposals(report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return code
    if args.night_replay:
        report, code = night_replay(home, now)
        if not args.json:
            _print_night(report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return code
    roster_rows = None if args.no_roster else fetch_roster(args.port)
    try:
        report, code = finished_check(home, now, latest_clock(now, (hour, minute)), args.window_h,
                                      roster_rows, not args.no_roster)
    except Exception as exc:          # 読みの途中の失敗（ロック等）を「止まる」（終了 1）と取り違えない＝判定できない
        report = {"id": "R143-A1", "go": None, "at": _iso(now), "why": f"読みの途中で失敗（{type(exc).__name__}）",
                  "today": {"exit": EXIT["short"], "result": "データ不足（読みの途中で失敗）", "checks": {}}}
        code = EXIT["short"]
    if not args.json:
        _print_human(report)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
