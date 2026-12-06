#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""記録係（hooks/office-event.sh）1 回の時間を、形ごとに測る（R146-P1・2026-12-03）。

  python3 tools/hook_clock.py [--hook PATH | --installed] [-n 回数] [--day YYYY-MM-DD] [--json]

なぜ要るか: この hook は全部の会話の全部の道具に、前と後の 2 回ずつ付く（本人の実データ 12/02＝1 日 39,028 回）。
受入の条件（1 回 150 ms 未満）の内でも、回数を掛けると 1 日で 1 時間を超える。直しの効き目を数字で見る道具。

測り方: 一時の HOME（OFFICE_HOME）へ向けて、決まった入力を形ごとに n 回流し、中央値と最小を出す。本物の記録には書かない。
重み付け: 本物の記録（~/.claude/office_events/<日>.jsonl・読むだけ・数えるのは ev と tool だけ）の回数を掛けて 1 日の合計を出す。
後の Bash の行は、コマンドに分類の語（git・test など）が在ったかを記録に残していない＝「全部が軽い道」〜「全部が重い道」の幅で出す。
**git commit の照合は含まない**: commit を打つ呼び出しは、前の行で HEAD を控え（git を 1 回）、後の行で比べ直す（git を 1 回・控えが
まだ無ければ最長 0.5 秒待つ）。この測りの入力は commit を打たない＝ 1 日の合計は「commit の照合と待ちを除いた見積もり」
（commit が 1 日 250 回なら、上に最大で 2〜3 分乗る）。
python は hook と同じ控え（~/.claude/.office_python）を使う。負荷の高い機では数字が膨らむ＝直す前後は同じ時に続けて測る。
"""
import argparse
import collections
import datetime
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SID = "11111111-2222-4333-8444-555555555555"


def payload(ev, tool="", cmd="ls -la", out="a\n" * 50):
    d = {"session_id": SID, "transcript_path": "/x/y.jsonl", "cwd": "/Users/x/proj", "permission_mode": "default",
         "hook_event_name": ev, "tool_use_id": "toolu_01ABCDEFGH"}
    if tool:
        d["tool_name"] = tool
        d["tool_input"] = {"command": cmd, "description": "d"} if tool == "Bash" else {"file_path": "/Users/x/proj/a/b.py"}
    if ev == "PostToolUse":
        d["tool_response"] = {"stdout": out, "stderr": "", "interrupted": False}
    return json.dumps(d).encode("utf-8")


SHAPES = [   # 名前・説明・入力・書かれるはずの行の（ev, tool, kind）
    ("pre_other", "前・Bash 以外", payload("PreToolUse", "Read"), ("PreToolUse", "Read", "")),
    ("post_other", "後・Bash 以外", payload("PostToolUse", "Read"), ("PostToolUse", "Read", "")),
    ("pre_bash", "前・Bash", payload("PreToolUse", "Bash"), ("PreToolUse", "Bash", "")),
    ("post_bash_light", "後・Bash（分類の語なし）", payload("PostToolUse", "Bash"), ("PostToolUse", "Bash", "")),
    ("post_bash_heavy", "後・Bash（分類の語あり）", payload("PostToolUse", "Bash", "python3 -m unittest tests.test_x -q",
                                                     "....\nRan 4 tests in 0.1s\n\nOK\n"), ("PostToolUse", "Bash", "test")),
    ("other", "道具の外（Stop など）", payload("Stop"), ("Stop", "", "")),
]


def event_rows(home):
    """一時の置き場に書かれた記録の行（日ごとのファイルだけ・測りの会話の id の行だけ）→ (ev, tool, kind) の並び。
    hook が python を起こせない時に書く hook_errors.jsonl の行は数えない（記録が 1 行も無いのに成功と言わない）。"""
    d = os.path.join(home, ".claude", "office_events")
    out = []
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if len(name) != len("2026-01-01.jsonl") or not name.endswith(".jsonl") or name.startswith("hook_"):
            continue
        with open(os.path.join(d, name), "rb") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("sid") == SID:
                    out.append((r.get("ev"), r.get("tool"), r.get("kind")))
    return out


def measure(hook, n):
    home = tempfile.mkdtemp(prefix="hookclock-")
    try:
        os.makedirs(os.path.join(home, ".claude"))
        cache = Path.home() / ".claude" / ".office_python"
        if cache.is_file():
            shutil.copy(cache, os.path.join(home, ".claude", ".office_python"))
        env = dict(os.environ, OFFICE_HOME=home)
        out = {}
        want = []
        for key, _label, data, shape in SHAPES:
            want += [shape] * n
            ts = []
            for _ in range(n):
                t = time.perf_counter()
                subprocess.run(["/bin/bash", str(hook)], input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                ts.append((time.perf_counter() - t) * 1000)
            out[key] = {"median": round(statistics.median(ts), 1), "min": round(min(ts), 1)}
        got, need = collections.Counter(event_rows(home)), collections.Counter(want)
        return out, sum(min(got[k], need[k]) for k in need)        # 形（ev・tool・kind）が合う行だけを数える
    finally:
        shutil.rmtree(home, ignore_errors=True)


def counts(day):
    """本物の記録の、その日の回数（形ごと）。読めなければ None。本文は元から無い＝ ev と tool だけを数える。"""
    path = Path.home() / ".claude" / "office_events" / (day + ".jsonl")
    c = dict.fromkeys(("pre_other", "post_other", "pre_bash", "post_bash", "other"), 0)
    try:
        with open(path, "rb") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                ev, bash = r.get("ev"), r.get("tool") == "Bash"
                if ev == "PreToolUse":
                    c["pre_bash" if bash else "pre_other"] += 1
                elif ev in ("PostToolUse", "PostToolUseFailure"):
                    c["post_bash" if bash else "post_other"] += 1
                else:
                    c["other"] += 1
    except OSError:
        return None
    return c


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hook", default=str(ROOT / "hooks" / "office-event.sh"))
    ap.add_argument("--installed", action="store_true", help="配った先（~/.claude/hooks/office-event.sh）を測る")
    ap.add_argument("-n", type=int, default=20)
    ap.add_argument("--day", default=(datetime.date.today() - datetime.timedelta(days=1)).isoformat())
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    hook = Path.home() / ".claude" / "hooks" / "office-event.sh" if a.installed else Path(a.hook)
    if not hook.is_file():
        print(f"hook が無い: {hook}", file=sys.stderr)
        return 2
    n = max(1, a.n)
    m, rows = measure(hook, n)
    c = counts(a.day)
    res = {"hook": str(hook), "n": n, "ms": m, "rowsWritten": rows, "rowsExpected": n * len(SHAPES), "day": a.day, "counts": c}
    if c:
        base = (c["pre_other"] * m["pre_other"]["median"] + c["post_other"] * m["post_other"]["median"]
                + c["pre_bash"] * m["pre_bash"]["median"] + c["other"] * m["other"]["median"])
        total = sum(c.values())
        res["dayMinutes"] = [round((base + c["post_bash"] * m[k]["median"]) / 60000, 1) for k in ("post_bash_light", "post_bash_heavy")]
        res["calls"] = total
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return 0 if rows == n * len(SHAPES) else 1
    print(f"hook: {hook}（各 {n} 回・一時の置き場）")
    for key, label, _data, _shape in SHAPES:
        print(f"  {label:<24} 中央 {m[key]['median']:6.1f} ms  最小 {m[key]['min']:6.1f} ms")
    print(f"  形どおりに書かれた行: {rows}（期待 {n * len(SHAPES)}）")
    if c:
        lo, hi = res["dayMinutes"]
        print(f"{a.day} の回数（{res['calls']:,} 回＝前 {c['pre_other'] + c['pre_bash']:,}・後 {c['post_other'] + c['post_bash']:,}・"
              f"ほか {c['other']:,}）で重み付けた 1 日の合計: {lo}〜{hi} 分（commit の照合と待ちを除く見積もり）")
    else:
        print(f"{a.day} の記録が読めない＝重み付けは出さない")
    return 0 if rows == n * len(SHAPES) else 1


if __name__ == "__main__":
    sys.exit(main())
