#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""待ちの札の口と、会話の「待ちの理由」（R147 V2-a・2026-12-03・契約の正本= docs/waits.md）。

本人の要望（12/03）「待機場所っていうような項目を作って、エージェントが待機してる様子を表現してほしい」の材料。
会話の行に `wait`＝ `{k, n?, lane?}` を足す（無ければ鍵ごと無い）:
  turn   順番待ち      その機で同時に動かせる数の決まり（重い検査・画像・git などの列）に並んでいる。n＝順番（1 が先頭）
  quota  枠の回復待ち  使用量の上限で止まったまま（合成のエラー行の種類 limit＝会話がまだ続きを始めていない）
  idle   指示待ち      ターンを終えて、人の次の指示を待っている（state が waiting・確認待ちでない）
確認待ち（ask）の会話には付けない（受付に立つ＝人を呼んでいる）。turn と quota は `state` を問わない（順番待ちの会話は道具が走っている
＝ working のまま・長く並べば resting にもなる）。idle は waiting の時だけ（休憩の会話は指示待ちと言わない）。
回復の時刻は載せない（会話がどのアカウントの枠で止まったかを確かめる材料が無い・docs/waits.md 1 節）。

順番待ちの材料＝「待ちの札」: 外の道具が ~/.claude/office_waits/<名前>.json に置く小さなファイル。このモジュールは**読むだけ**
（書き手は外の道具・掃除は死んだ札だけ）。札から会話を引くのは pid の先祖だけ（時刻・cwd・名前で決めない＝ docs/session-identity.md の掟）。
偽の札は表示を変えるだけ（許可・投函にはつながらない）＝同じユーザーのプロセスなら置ける、は契約に書いてある。

stdlib のみ・flat。office_server を import しない。例外を外へ出さない（札が壊れていても走査を落とさない）。
"""
import json
import math
import os
import re
import stat

import source_procs

WAIT_DIRNAME = "office_waits"
TICKET_MAX = 1024            # 札 1 枚の大きさの上限（バイト）
TICKETS_MAX = 64             # 1 回に読む札の上限（名前の順）
WAIT_STALE = 45.0            # 心拍（mtime）がこれより古い札は死んだ札（書き手は 30 秒以内ごとに書き直すか触る）
PRUNE_AFTER = 600.0          # 死んだ札を消すまで
FUTURE_SKEW = 300.0          # since が未来すぎる札は捨てる
SINCE_MAX = 7 * 86400.0      # 1 週間より前から待っている札は捨てる
START_SLACK = 2.0            # since がプロセスの起動より前（pid の使い回し）を見る時の余裕
PARENT_DEPTH = 16            # 先祖をたどる段数
AHEAD_MAX = 998
N_MAX = 99                   # 外へ出す順番の上限
KINDS = ("turn", "quota", "idle")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.json\Z")
_LANE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,23}\Z")


def wait_dir(home):
    return os.path.join(str(home), ".claude", WAIT_DIRNAME)


def _int(value, low, high):
    """bool でない整数で low..high の時だけその値。それ以外は None。"""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def _number(value):
    """bool でない有限の数だけ float で返す。float にできない大きな整数（1 KiB の札にも書ける）も None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _open_dir(home):
    """札の置き場をフォルダとして開いた fd（リンクはたどらない）。無い・フォルダでない時は None。閉じるのは呼び手。"""
    try:
        return os.open(wait_dir(home), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None


def _read_ticket(name, dir_fd):
    """札 1 枚 → (dict, mtime)。通常のファイル（リンクでない・ハードリンクでない）で TICKET_MAX 以内の JSON の dict の時だけ。
    名前は開いた置き場の fd を基準に引く（道筋を引き直さない）。"""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None
        raw = os.read(fd, TICKET_MAX + 1)   # 上限より 1 バイト多く読む＝大きすぎる札（読む間に伸びた札も）を下で断る
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > TICKET_MAX:
        return None
    try:
        data = json.loads(raw)
    except ValueError:                      # UnicodeDecodeError も ValueError の仲間
        return None
    return (data, st.st_mtime) if isinstance(data, dict) else None


def norm_ticket(data, mtime, now):
    """札の中身を検めて {pid, lane, since, ahead} に直す。1 つでも外れたら None（毒の値を行に運ばない）。"""
    if not isinstance(data, dict) or _int(data.get("v"), 1, 1) is None:      # True は 1 と等しい＝型まで見る
        return None
    pid = _int(data.get("pid"), 2, 2 ** 31 - 1)
    lane = data.get("lane")
    since = _number(data.get("since"))
    ahead = _int(data.get("ahead"), 0, AHEAD_MAX)
    if pid is None or ahead is None or since is None or not isinstance(lane, str) or not _LANE_RE.match(lane):
        return None
    if not now - SINCE_MAX <= since <= now + FUTURE_SKEW:
        return None
    if not -FUTURE_SKEW <= now - mtime <= WAIT_STALE:   # 心拍が古い（か、未来すぎる）＝死んだ札
        return None
    return {"pid": pid, "lane": lane, "since": since, "ahead": ahead}


def read_tickets(home, now):
    """生きている札（心拍が新しく、形の正しい札）の並び。置き場が無い・読めない時は []。pid の生死はここでは見ない。"""
    dir_fd = _open_dir(home)
    if dir_fd is None:
        return []
    try:
        try:
            names = sorted(n for n in os.listdir(dir_fd) if _NAME_RE.match(n))[:TICKETS_MAX]
        except OSError:
            return []
        out = []
        for name in names:
            got = _read_ticket(name, dir_fd)
            ticket = norm_ticket(got[0], got[1], now) if got else None
            if ticket:
                out.append(ticket)
        return out
    finally:
        os.close(dir_fd)


def session_pid(tree, pid, session_pids):
    """pid の先祖（自分を含む）を近い方から PARENT_DEPTH 段たどり、最初に当たった会話の pid。当たらなければ None。"""
    seen = set()
    for _ in range(PARENT_DEPTH + 1):
        if pid in session_pids:
            return pid
        proc = tree.get(pid)
        if proc is None or pid in seen:
            return None
        seen.add(pid)
        pid = proc.ppid
    return None


def turn_waits(home, now, pids, read_tree=None):
    """順番待ちの会話 → {session: {"k": "turn", "n": 順番, "lane": 列の名前}}。**分からなかった回は None**（札は在るのにプロセスの一覧が
    読めない・途中で失敗した）＝呼び手はその回、誰にも待ちの理由を付けない（順番待ちかもしれない人を指示待ちと言わない）。

    pids は {会話のプロセスの pid: session}。**`claude agents --json` で確かめた pid だけ**を渡す（表示の行の pid は、止まった裏のジョブの
    控えから補った古い値のことがある＝使い回された pid の子の札を、前の会話に付けない）。札が 1 枚も無い・pids が空の時は **ps を読まない**。
    札の pid が居ない・起動の時刻が読めない・since がそのプロセスの起動より前（pid の使い回し）・先祖に会話が居ない札は捨てる。
    1 つの会話に札が複数あれば、いちばん前から待っている札（since が小さい）を採る。"""
    try:
        tickets = read_tickets(home, now)
        if not tickets:
            return {}
        owners = {}
        for pid, session in (pids or {}).items():
            if _int(pid, 2, 2 ** 31 - 1) is not None and isinstance(session, str) and session:
                owners[pid] = session
        if not owners:
            return {}
        tree = (read_tree or source_procs.read_tree)()
        if not tree:
            return None
        best = {}
        for ticket in tickets:
            proc = tree.get(ticket["pid"])
            if proc is None:
                continue
            started = source_procs.lstart_epoch(proc.lstart)
            if started is None or ticket["since"] < started - START_SLACK:
                continue
            owner = session_pid(tree, ticket["pid"], owners)
            if owner is None:
                continue
            session = owners[owner]
            if session not in best or ticket["since"] < best[session]["since"]:
                best[session] = ticket
        return {session: {"k": "turn", "n": min(N_MAX, t["ahead"] + 1), "lane": t["lane"]} for session, t in best.items()}
    except Exception:                       # noqa: BLE001  札の口の失敗で走査を落とさない（分からなかった回）
        return None


def reason(row, turn=None):
    """行の待ちの理由（無ければ None）。優先＝確認待ちには付けない → 順番待ち → 枠の回復待ち → 指示待ち。
    順番待ちと枠の回復待ちは state を問わない（札が生きている・上限のエラーのまま続きを始めていない、が根拠）。
    指示待ちは state が waiting の時だけ（休憩の会話は指示待ちと言わない）。
    別の機の稼働体（external）と出勤の口の Bot には付けない（待機場所に座るのは、この機の会話だけ）。"""
    if not isinstance(row, dict) or row.get("external") or row.get("vendor") == "bot":
        return None
    if row.get("ask") or row.get("approvalMin") or row.get("question"):
        return None
    if isinstance(turn, dict) and turn.get("k") == "turn":
        return dict(turn)
    err = row.get("err")
    if isinstance(err, dict) and err.get("k") == "limit":
        return {"k": "quota"}
    if row.get("state") == "waiting":
        return {"k": "idle"}
    return None


def clean(value):
    """`wait` を、中継へ載せてよい形だけに刈る（種類の enum と、順番 1〜N_MAX）。形が違えば None。
    列の名前 `lane` は載せない（外の道具が付けた名前＝手元の画面だけ）。"""
    if not isinstance(value, dict) or not isinstance(value.get("k"), str) or value["k"] not in KINDS:
        return None
    out = {"k": value["k"]}
    n = _int(value.get("n"), 1, N_MAX)
    if value["k"] == "turn" and n is not None:
        out["n"] = n
    return out


def prune(home, now):
    """死んだ札（心拍が PRUNE_AFTER より古い・名前が決まりどおりの通常のファイル）を消す。消した数を返す。例外を出さない。
    置き場は開いたフォルダの fd を基準に見て消す（掃除の途中で置き場がリンクへ替わっても、別の場所の同じ名前のファイルを消さない）。
    消す直前にもう一度古さを見る（見た後に書き手が置き直した札を消す窓を狭める・それでも消えた札は書き手が置き直す＝契約 2 節）。"""
    dir_fd = _open_dir(home)
    if dir_fd is None:
        return 0
    removed = 0
    try:
        try:
            names = [n for n in os.listdir(dir_fd) if _NAME_RE.match(n)]
        except OSError:
            return 0
        for name in names:
            try:
                for _ in range(2):
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or now - st.st_mtime <= PRUNE_AFTER:
                        break
                else:
                    os.unlink(name, dir_fd=dir_fd)
                    removed += 1
            except OSError:
                continue
    finally:
        os.close(dir_fd)
    return removed
