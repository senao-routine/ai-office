# -*- coding: utf-8 -*-
"""R142-S1-0 ②: 画面の計器 `~/.claude/office_funnel.jsonl` の正本（表・度数の枠・書き方・読み方）。
標準ライブラリだけ・Python 3.9 の書き方・office_server を import しない（tools/funnel_report.py・tools/approval_flow_stats.py も
ファイルの場所でこの表を読む＝表を 2 本にしない）。14 日分の度数を見る道具＝1 件の欠けは許し、動く部品を減らす（本人裁定 2026-11-21）。

- 1 行 1 事象の追記（0600・O_APPEND の 1 回の write・世代は 1 本だけ）。行は `{"v":1,"ts":<秒>,"ev":<事象>, …}`。
  書き手も読み手も、リンク（シンボリック・ハード）と FIFO は開かない・通常のファイルだけ（別のファイルへ書かない・読み手が止まらない）。
- 持つのは事象の名前・度数の枠・決まった記号（kind・level・mac）だけ。本文・コマンド・パス・セッション id・askId は持たない
  （office_json に載せない・中継に出さない）。例外は後の段（R142-S3b-1）が足す のぞき窓の開閉の会話の印だけ（r142-r144-shared.md 4 節 #22）。
- 書き手は daemon だけ: POST /api/funnel（画面の事象＝UI_EVENTS・Origin 必須）と、GET /api/office が掲示を最初に画面へ返した時（ask_seen）。
- 常駐は足すだけ: 固い上限（MAX_BYTES＝4 MiB）に達したファイルには足さない（落とす）。14 日より古い行の掃除は常駐の起動時に 1 回だけ（prune）。
"""
import collections
import json
import math
import os
import stat
import threading
import time

FILE_NAME = "office_funnel.jsonl"
KEEP_SEC = 14 * 86400              # 起動時の掃除で残す行の古さ
MAX_BYTES = 4 * 1024 * 1024        # 固い上限（達したファイルには足さない）
READ_MAX = 2 * MAX_BYTES           # 読み手が計器から読む上限（これを超えるのは手で置いた物）
LOG_READ_MAX = 64 * 1024 * 1024    # 監査・hook の記録の 1 ファイルから読む上限（監査は 5 MiB で回る・hook の記録は 1 日 1 ファイル）
# 1 行の上限（超える行は JSON を読まずに捨てる＝Python 3.9 は長い十進の整数の変換に上限が無く、起動や日報が止まる）。
# 計器の正規の行は表の記号だけ（実際は 120 バイトほど）・監査の行は数 KiB まで
LINE_MAX = 512
LOG_LINE_MAX = 64 * 1024

# 許可の入口の記号（画面 → 回答ファイルの via → hook の decide の監査の行）。表示と計数のためで認証ではない。
# hook（hooks/office-approval-wait.sh）は同じ表の写しを持つ（tests/test_approval_hook.py が一致を見る）
APPROVAL_VIA = ("app-key", "app-click", "app-armed")

# 画面が POST /api/funnel で送れる事象。UI_TIMED は所要の ms を添えられる（ファイルには度数の枠だけを書く）。
#   key／click／armed＝カードを見てから押すまで（数字キー・マウス・2 回押しの 1 回目）・delay_show＝掲示から画面に出るまで・
#   delay_reply＝許可の POST の所要・notif_open＝通知から開いた・misallow＝「取り違えた」の申告
UI_TIMED = ("key", "click", "armed", "delay_show", "delay_reply")
UI_EVENTS = UI_TIMED + ("notif_open", "misallow")
# daemon が自分で書く事象: ask_seen＝掲示を最初に画面へ返した（askId ごとに 1 回・GET /api/office の出口）
SERVER_EVENTS = ("ask_seen",)
EVENTS = UI_EVENTS + SERVER_EVENTS

# 度数の枠（秒の区間・**下端を含まず上端を含む**＝(下端, 上端]）。境目は計画書の判断に合わせる: 0.1 秒＝返事の所要の上限
# （ちょうど 100 ms は le0.1＝予算の内）・0.4〜0.8 秒＝数字キーを押すまでの山（止める印）・3 秒＝掲示から画面まで（遅れ詰めの判断）
BIN_EDGES = (0.1, 0.2, 0.4, 0.8, 1.5, 3.0, 6.0, 15.0, 60.0)
BINS = ("le0.1", "0.1-0.2", "0.2-0.4", "0.4-0.8", "0.8-1.5", "1.5-3", "3-6", "6-15", "15-60", "gt60")
MS_MAX = 3600 * 1000

# 行に足してよい欄と、その値の表（ここに無い欄・値は書かない）
FIELDS = {"bin": BINS, "kind": ("permission", "question"), "level": ("remote", "review", "mac", "unjudged"), "mac": (0, 1)}

UI_RATE = (300, 60.0)            # 画面の事象は 60 秒に 300 件まで（壊れた画面が回し続けても 14 日の記録を押し流さない）

_LOCK = threading.Lock()
_RATE = collections.deque()


class ReadError(OSError):
    """計器・監査が在るのに読めない（権限・入出力の失敗・リンク・FIFO・大きすぎる）。「無い」とは別＝集計は答えない。"""


def bin_of(seconds):
    """秒 → 度数の枠の記号（(下端, 上端] の枠）。"""
    for edge, label in zip(BIN_EDGES, BINS):
        if seconds <= edge:
            return label
    return BINS[-1]


def bin_upper(label):
    """枠の上端の秒（最後の枠は inf）。"""
    i = BINS.index(label)
    return BIN_EDGES[i] if i < len(BIN_EDGES) else math.inf


def path_of(home):
    return os.path.join(str(home), ".claude", FILE_NAME)


def _ms_ok(ms):
    """0〜1 時間の ms か（整数は float に直さずに比べる＝巨大な整数でも OverflowError にしない・bool と NaN・inf は断る）。"""
    if isinstance(ms, bool):
        return False
    if isinstance(ms, int):
        return 0 <= ms <= MS_MAX
    return isinstance(ms, float) and math.isfinite(ms) and 0 <= ms <= MS_MAX


def parse_ui(data):
    """POST /api/funnel の本文を検める → (書く欄の dict, None) か (None, 断りの理由)。
    受けるのは {ev: UI_EVENTS の 1 つ, ms?: 0〜1 時間の数（UI_TIMED だけ）} だけ。ほかの鍵が 1 つでもあれば断る。"""
    if not isinstance(data, dict):
        return None, "bad body"
    if set(data) - {"ev", "ms"}:
        return None, "unknown keys"
    ev = data.get("ev")
    if not isinstance(ev, str) or ev not in UI_EVENTS:
        return None, "unknown event"
    rec = {"ev": ev}
    if "ms" in data:
        ms = data["ms"]
        if ev not in UI_TIMED:
            return None, "no ms for this event"
        if not _ms_ok(ms):
            return None, "bad ms"
        rec["bin"] = bin_of(ms / 1000.0)
    return rec, None


def ui_rate_ok(now=None):
    """画面の事象の流量の上限（この daemon の中だけ・メモリ）。上限の中なら数えて True。"""
    now = time.monotonic() if now is None else now
    limit, window = UI_RATE
    with _LOCK:
        while _RATE and now - _RATE[0] >= window:
            _RATE.popleft()
        if len(_RATE) >= limit:
            return False
        _RATE.append(now)
        return True


def record(ev, now=None, **fields):
    """1 行の dict（表に無い事象・欄・値なら None）。"""
    if ev not in EVENTS:
        return None
    out = {"v": 1, "ts": int(time.time() if now is None else now), "ev": ev}
    for k, v in fields.items():
        allowed = FIELDS.get(k)
        if allowed is None or not any(type(v) is type(a) and v == a for a in allowed):    # 型も表と同じ（True・1.0 を 1 にしない）
            return None
        out[k] = v
    return out


def append(home, ev, now=None, **fields):
    """1 行を足す（fail-soft・行の全部を書けたら True）。表に無い事象・欄・値は書かない。
    開いた fd が通常のファイルで、ハードリンクが 1 本（st_nlink == 1）で、固い上限（MAX_BYTES）に達していないときだけ書く
    ＝別のファイル（transcript 等）へのハードリンクに足さない・権限も変えない・上限に達したら落とす（太り続けない）。"""
    rec = record(ev, now, **fields)
    if rec is None:
        return False
    line = _encode(rec)
    path = path_of(home)
    try:
        with _LOCK:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size >= MAX_BYTES:
                    return False
                if st.st_mode & 0o777 != 0o600:
                    os.fchmod(fd, 0o600)
                return os.write(fd, line) == len(line)     # 一部だけ書けた（ディスクの満杯など）は成功にしない
            finally:
                os.close(fd)
    except OSError:
        return False


def prune(home, now=None):
    """常駐の起動時に 1 回だけ（main() が serve を始める前）: 表に合う 14 日の内の行だけを、検めた dict から書き直して残し、それでも上限に
    達していれば新しい側を上限の半分まで。確かめた fd の中だけで直す（道筋で触るのは開く 1 回だけ）: O_RDWR・O_NOFOLLOW・O_NONBLOCK で
    開き、通常のファイルで st_nlink == 1 なら、変わるときだけ同じ fd の先頭から書き、全部書けたらその長さへ切り詰める。途中で落ちたら
    頭が新しく尻尾が古い形になりうる（読み手は壊れた行を飛ばす・次の起動でまた掃除する）。失敗したら何もしない（例外は外へ出さない）。"""
    now = time.time() if now is None else now
    try:
        fd = os.open(path_of(home), os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return False
        data = _read_all(fd, READ_MAX)
        out = b"".join(_encode(r) for r in map(_row, data.split(b"\n")) if r and now - r["ts"] <= KEEP_SEC)
        if len(out) >= MAX_BYTES:                                  # 掃除の後も上限に達している＝新しい側を上限の半分まで
            out = out[out.index(b"\n", len(out) - MAX_BYTES // 2 - 1) + 1:]
        if out == data or os.pwrite(fd, out, 0) != len(out):      # 変わらない・全部は書けなかった（切り詰めない）
            return False
        os.ftruncate(fd, len(out))
        return True
    except Exception:                          # noqa: BLE001 - 掃除の失敗で起動を止めない
        return False
    finally:
        os.close(fd)


def _row(line):
    """掃除で残す行の形: 長すぎない・読める・v が 1・ts が整数・事象名と鍵と値が表に合う → 検めた dict（合わなければ None）。"""
    if len(line) > LINE_MAX:
        return None
    try:
        r = json.loads(line)
    except ValueError:
        return None
    if not isinstance(r, dict) or set(r) - {"v", "ts", "ev"} - set(FIELDS) or type(r.get("v")) is not int \
            or r["v"] != 1 or type(r.get("ts")) is not int or not 0 <= r["ts"] < 2 ** 40:
        return None
    return record(r.get("ev"), r["ts"], **{k: v for k, v in r.items() if k in FIELDS})


def _encode(rec):
    return (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _read_all(fd, cap):
    """開いた fd から cap バイトまで読む（超えたら ReadError）。"""
    chunks, left = [], cap + 1
    while left > 0:
        b = os.read(fd, min(left, 1 << 20))
        if not b:
            break
        chunks.append(b)
        left -= len(b)
    data = b"".join(chunks)
    if len(data) > cap:
        raise ReadError("too large")
    return data


def read_bytes(path, cap=None):
    """読み手の開き方（計器・監査・hook の記録）: リンク（シンボリック・ハード＝st_nlink が 1 でない）を読まない・FIFO で止まらない
    （O_NOFOLLOW・O_NONBLOCK）・通常のファイルだけ・cap バイトまで（既定 READ_MAX）。→ bytes（無いときは None）。
    在るのに読めない（権限・入出力・リンク・FIFO・cap 超え）は ReadError。"""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ReadError(f"open: {type(e).__name__}") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ReadError("not a plain file")
        return _read_all(fd, READ_MAX if cap is None else cap)
    except ReadError:
        raise
    except OSError as e:
        raise ReadError(f"read: {type(e).__name__}") from e
    finally:
        os.close(fd)


def parse_rows(data, line_max=LINE_MAX):
    """bytes → 行の dict の列（line_max バイトを超える行は JSON を読まずに捨てる・壊れた行・dict でない行も飛ばす）。
    監査と hook の記録は line_max=LOG_LINE_MAX で読む。"""
    out = []
    for line in (data or b"").split(b"\n"):
        if len(line) > line_max:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def read_rows(home):
    """計器の行（読むだけ）。無ければ空・在るのに読めなければ ReadError（「無い」と同じにしない）。"""
    return parse_rows(read_bytes(path_of(home)))
