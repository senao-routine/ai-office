# -*- coding: utf-8 -*-
"""今の実物の採取（tests/fixtures/live）に居ない形を、前の採取に記録された形のまま足す行（R144-M3・正本= docs/session-identity.md の 6 節）。

採取はその瞬間の木だけを写す。2026-11-24 の昼の採取（デスクトップアプリの中の会話が生きている）は、部屋（Remote Control）を
電話から使っていない時刻で、部屋の子（`--print --sdk-url`）が 1 本も居ない（部屋の本体は居る）。部屋の子を見る守り
（expected_rows に入る・場所の札が room・置き場の地図で画面なし）を消さないため、前の採取（2026-11-20）に記録された部屋の子の
形を、今の採取の部屋の本体の下へ足す。足すのは記録された形だけ（引数＝旗の名前・tty と lstart は部屋の本体と同じ・登録簿の
入口は sdk-cli・tmux の項は本体の pane の項）。部屋の子の居る時刻に採り直したら、足さずに実物の行で同じ守りを見る（room_children）。
待っている行（status が waiting）も同じ: 昼の採取には居ない＝前の採取（2026-11-24 の朝）に記録された形を 1 行に当てる（waiting_rows）。
裏の会話（claude --bg）も同じ: 採取に居ない＝2026-11-27 の確かめ（U15・CLI 2.1.321・依頼元が実物で 3 回・結果の正本は計画の作業フォルダの
U15.result.json と U15-tree.result.json）に記録された形を足す（bg_session）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import source_procs as sp  # noqa: E402

# 2026-11-20 の採取の部屋の子の引数（匿名化済みの形のまま）と、その登録簿の入口
ROOM_CHILD_ARGS = ("/fixture/bin/claude.exe --print --sdk-url --session-id --input-format --output-format"
                   " --replay-user-messages --resume --mcp-config --append-system-prompt-file --model --effort --allowedTools")
ROOM_CHILD_ENTRYPOINT = "sdk-cli"
# 2026-11-24 の朝の採取の待っている行の項（匿名化済みの形のまま・ほかの項は今の採取の行のまま）
WAITING_FIELDS = (("status", "waiting"), ("waitingFor", "input needed"))
# U15（2026-11-27）に記録された裏の会話の形（引数は旗の名前とサブコマンドだけ＝値〔ソケットの名前・--origin の値〕は捨てる）:
# 一覧の行の pid＝roster の replPid＝claude bg-spare（tty あり）→ 親＝roster の pid＝claude bg-pty-host（tty なし）→ 親＝claude.exe daemon run
# （ppid 1・tty なし）。daemon は予備の 1 組（tty なしの bg-spare とその bg-pty-host・一覧に無い）も起こしている。どれも同じ秒に起きた。
BG_DAEMON_ARGS = "claude.exe daemon run --origin"
BG_HOST_ARGS = "claude bg-pty-host --bg-pty-host"
BG_SPARE_ARGS = "claude bg-spare --bg-spare"
# 行の鍵（pid つきの行・行に pid が付くのは起こして 0.1〜1.2 秒から claude stop まで＝state が done／blocked でも）と、pid の付く前の行の鍵
BG_ROW_KEYS = ("cwd", "id", "kind", "name", "pid", "sessionId", "startedAt", "state", "status")
BG_EARLY_ROW_KEYS = ("cwd", "id", "kind", "name", "sessionId", "startedAt", "state")
# roster の worker の鍵（procStart・replProcStart は UTC の lstart の綴り）
BG_WORKER_KEYS = ("attempt", "cliVersion", "cwd", "decModes", "dispatch", "pid", "procStart", "ptyAuth", "ptySock",
                  "rendezvousSock", "replPid", "replProcStart", "rvAuth", "sessionId", "startedAt")


def room_bodies(tree):
    """部屋の本体（サブコマンド remote-control の claude）の pid（小さい順）。"""
    return sorted(pid for pid, p in tree.items() if (sp.claude_rest(p.args) or ())[:1] == ("remote-control",))


def is_room_child(proc):
    """部屋の子（実行ファイルの後ろの語に --print と --sdk-url を持つ claude）か。"""
    rest = sp.claude_rest(proc.args)
    return rest is not None and "--print" in rest and "--sdk-url" in rest


def room_children(tree, count=2):
    """部屋の子の ps の行（足す物）と [(子の pid, 本体の pid)]。

    木に実物の部屋の子が居れば足さない（行は空・組は実物の（子, その親＝本体）の全部）。居なければ、部屋の本体の先頭から
    count 本の下へ、記録された形の部屋の子を 1 本ずつ足す。pid は木の最大の次から振る・tty と lstart は本体と同じ
    （前の採取でも部屋の子は本体の pane の tty を持っていた）。"""
    real = sorted((pid, p.ppid) for pid, p in tree.items() if is_room_child(p))
    if real:
        return [], real
    base = max(tree) + 1
    lines, pairs = [], []
    for i, body in enumerate(room_bodies(tree)[:count]):
        proc = tree[body]
        lines.append("%5d %5d %-8s %s     %s" % (base + i, body, proc.tty, proc.lstart, ROOM_CHILD_ARGS))
        pairs.append((base + i, body))
    return lines, pairs


def bg_session(tree, sid, tty="ttys090", state="done", status="idle", pid_on_row=True, lstart=None):
    """裏の会話 1 本（U15 に記録された形）→ {"lines": ps の行, "row": 一覧の background の行, "worker": roster の worker,
    "pids": {"daemon", "host", "spare", "idle_host", "idle_spare"}}。

    pid は木の最大の次から振る・lstart（ps の UTC の綴り）は渡さなければ木の最初の claude と同じ（架空の日付をそろえる＝roster の
    procStart はその lstart）。pid_on_row=False は行に pid も status も無い形＝起こした直後の約 1 秒（呼び手が state="working" と
    若い lstart を渡す）か、claude stop の後（state="done"・プロセスの行も roster の worker も無い＝呼び手は lines と worker を使わない）。"""
    base = max(tree) + 1
    lstart = lstart or next((p.lstart for _pid, p in sorted(tree.items()) if sp.claude_rest(p.args) is not None),
                            "Mon Jan  1 00:00:00 2001")
    pids = {"daemon": base, "host": base + 1, "spare": base + 2, "idle_host": base + 3, "idle_spare": base + 4}
    shape = ((pids["daemon"], 1, "??", BG_DAEMON_ARGS), (pids["host"], pids["daemon"], "??", BG_HOST_ARGS),
             (pids["spare"], pids["host"], tty, BG_SPARE_ARGS), (pids["idle_host"], pids["daemon"], "??", BG_HOST_ARGS),
             (pids["idle_spare"], pids["idle_host"], "??", BG_SPARE_ARGS))
    lines = ["%5d %5d %-8s %s     %s" % (pid, ppid, t, lstart, args) for pid, ppid, t, args in shape]
    row = {"cwd": "/fixture/90", "id": sid[:8], "kind": "background", "name": "s-90", "sessionId": sid,
           "startedAt": 978307200000, "state": state}
    if pid_on_row:
        row.update(pid=pids["spare"], status=status)
    worker = {"attempt": 1, "cliVersion": "0.0.0", "cwd": "/fixture/90", "decModes": [], "dispatch": {}, "pid": pids["host"],
              "procStart": lstart, "ptyAuth": "", "ptySock": "", "rendezvousSock": "", "replPid": pids["spare"],
              "replProcStart": lstart, "rvAuth": "", "sessionId": sid, "startedAt": 978307200000}
    return {"lines": lines, "row": row, "worker": worker, "pids": pids}


def waiting_rows(rows):
    """一覧の行（claude agents --json の list）の写しと、待っている interactive の行（status が waiting か waitingFor を持つ）の
    sessionId の集合。実物の待っている行が居なければ、先頭の interactive の行を記録された形の待っている行にして返す
    （居れば写しはそのまま・集合は実物の待っている行＝次の採取で待っている行が入っても空振りしない）。"""
    rows = [dict(r) if isinstance(r, dict) else r for r in rows]
    inter = [r for r in rows if isinstance(r, dict) and r.get("kind") == "interactive"]
    waiting = {r.get("sessionId") for r in inter if r.get("status") == "waiting" or r.get("waitingFor")}
    if waiting or not inter:
        return rows, waiting
    inter[0].update(WAITING_FIELDS)
    return rows, {inter[0].get("sessionId")}
