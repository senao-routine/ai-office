# -*- coding: utf-8 -*-
"""置き場の地図（R142-S3a・読むだけ）: 動いている会話と tmux の pane を pid で結ぶ。契約の正本= docs/hosts.md。

  snapshot(max_age=None, newer_than=None) -> Hosts(ok, at, by_sid:{sid: HostRow}, unlisted:{sid: key}, stale)
  resolve_host(session, newer_than=None)   -> Hosts（その 1 会話の分だけ・同じ形）
  HostRow = (kind, key, sock, own, in_ledger, win, pane, size)
  hosts_json(max_age=HOSTS_TTL)            -> GET /api/hosts の本文（office_json に載せない）
  ledger_get(key)・ledger_keys()           -> 型 A の台帳の読み口（読むだけ・書くのは後の段の office_host_ops）
  focus_plan(session)・select_window(...)   -> 本人が押した［ターミナルを前へ］の tmux の枝（office_server.focus_terminal が使う）

掟:
- 読み手は M3 の物を使う: 一覧= source_claude_bg.read_live（実体の道筋と環境は呼び手が渡す）・木= source_procs.read_tree・
  場所の札= session_identity.where_label（kind はその結果のまま＝分類を 2 本にしない）。ここで足すのは pid → 親 → pane の
  解決と会話の鍵と stale だけ。claude agents を自分で起こさない。
- tmux へ出す命令は許可表（READ_COMMANDS・WRITE_COMMANDS＝計画の正本 5 節のこの段の行）の中だけ。子を起こすのは _tmux の
  1 か所（office_proc.run_capture）。tests/test_tmux_gate.py が表と呼び手を固定する。
- 呼ばれたときだけ引く（裏のスレッドを持たない＝画面が見ていない間は tmux への照会 0）。
- office_json と中継に載せない。ps の引数・tmux のセッションの名前はメモリの中だけ（API とログに出さない）。
- 時刻・cwd・名前の近さで会話と pane を結ばない（識別の掟 I1＝pid の親子だけ）。他プロセスの環境は読まない。
- 台帳は読むだけ（作らない・書かない・掃除しない）。止め札 ~/.claude/office_tmux_off があれば tmux へ何も出さない。
"""
import json
import math
import os
import re
import shutil
import socket
import stat
import sys
import threading
import time
from collections import namedtuple
from pathlib import Path

try:
    import office_proc
    import session_identity
    import source_claude_bg
    import source_procs
except ModuleNotFoundError:  # importlib でファイルを直接読む場合
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_proc
        import session_identity
        import source_claude_bg
        import source_procs
    finally:
        del sys.path[0]

# 形は計画の正本 4 節 #7（ここが実装の正本）。kind＝where_label の札・key＝会話の鍵（tmux の窓に結べないときは None）・
# sock＝ソケットの名前・own＝型 A（アプリ専用）のソケットの pane・in_ledger＝鍵が型 A の台帳にある・win＝"@N"・pane＝"%N"・
# size＝窓の (桁, 行)。
HostRow = namedtuple("HostRow", "kind key sock own in_ledger win pane size")
Hosts = namedtuple("Hosts", "ok at by_sid unlisted stale")

TYPE_A_SOCKET = "aioffice"           # 型 A（アプリ専用の tmux）のソケットの名前
# 許可表（計画の正本 5 節のうち、この段が使える行）。読み取りは型 A・本人のソケットのどちらにも出せる。
READ_COMMANDS = ("list-sessions", "has-session", "list-panes", "list-windows", "list-clients",
                 "display-message", "show-options", "show-environment")
# 書く命令＝ソケットの種類（own＝型 A・user＝本人のソケット）ごとに出してよい物。この段は本人が押した
# ［ターミナルを前へ］の select-window（宛先は =<セッション>:@<窓> の修飾つき）を本人のソケットにだけ。
WRITE_COMMANDS = {"select-window": ("user",)}

HOSTS_TTL = 10.0                     # GET /api/hosts が使い回す古さ（秒）。画面は見ている間だけ 5 秒おきに引く（S3b-2）
FOCUS_GAP = 2.0                      # 同じ会話への select-window は 2 秒に 1 回まで（連打で本人の窓を踊らせない）
LIVE_TIMEOUT = 5.0                   # 一覧の読み手の上限時間（read_live と同じ）
TMUX_TIMEOUT = 1.0                   # tmux への 1 回の照会の上限
PROBE_TIMEOUT = 0.2                  # 1 つのソケットの生死を見る connect の上限
QUERY_BUDGET = 3.0                   # 1 回の地図でソケットを探す・照会する合計の上限（締切は 1 本・超えた分は照会の失敗）
WAIT_MAX = LIVE_TIMEOUT + source_procs.TREE_TIMEOUT + QUERY_BUDGET + 3.0   # 走っている地図を待つ上限
STALE_MAX = 300.0                    # 照会に失敗した間、最後の値を stale で見せる上限（秒）
PARENT_DEPTH = 14                    # 会話の pid から親をたどって pane を探す段の上限
APP_DEPTH = 64                       # tmux のクライアントから端末のアプリ（.app）を探す段の上限
MAX_ENTRIES = 4096                   # ソケットのフォルダで見る項目の上限
MAX_SOCKETS = 32                     # 照会する生きたソケットの上限
MAX_PANES = 4096                     # 1 つのソケットで読む pane の行の上限
OUT_LIMIT = 1024 * 1024              # tmux の出力の上限
LEDGER_MAX = 1024 * 1024             # 台帳のファイルの上限
LEDGER_VERSION = 1
LEDGER_PLACES = ("app", "borrow")    # 台帳の置き場（無い行は app＝型 A・borrow は S4c）
OFF_NAME = "office_tmux_off"         # アプリ自身の止め札（~/.claude/office_tmux_off）
FIXED_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
# 会話ごとの理由（閉じた語）。""＝その会話だけの窓がある
REASONS = ("", "room", "not_tmux", "no_proc", "no_pane", "shared", "panes", "hidden", "reused", "switching", "dup",
           "query", "off", "no_tmux")
# ［ターミナルを前へ］で窓を選んでよい理由（鍵があって、その窓に会話の pane が見える）。shared（どれの窓か決められない）は選ばない
FOCUS_REASONS = ("", "panes")
# 一覧の読み手がそもそも無い・止めてある（今までの道〔tmux に触れない〕へ戻す）。ほかの失敗は推さずに断る
LIVE_ABSENT = ("disabled", "no_cli", "no_reader")
# list-panes の書式（セッションの名前は最後＝名前の中の字で欄がずれない。tmux 3.x は名前のタブ・改行を逃がして持つ）。
# window_zoomed_flag・pane_active＝ほかの pane の拡大表示で対象の pane が隠れているかを読む（書式の欄を読むだけ）
PANE_FMT = "\t".join(("#{pid}", "#{start_time}", "#{pane_id}", "#{pane_pid}", "#{window_id}", "#{window_panes}",
                      "#{window_width}x#{window_height}", "#{pane_dead}", "#{window_zoomed_flag}", "#{pane_active}",
                      "#{session_attached}", "#{session_name}"))
CLIENT_FMT = "\t".join(("#{client_pid}", "#{client_tty}", "#{client_activity}", "#{client_session}"))

_SOCK_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
KEY_RE = re.compile(r"\Atmux:([A-Za-z0-9._-]{1,64}):([0-9]{1,10}):([0-9]{1,12}):(%[0-9]{1,10})\Z")
_SID_RE = re.compile(r"\A[A-Za-z0-9-]{8,64}\Z")
_PROJECT_RE = re.compile(r"\A[0-9a-f]{12}\Z")
TARGET_RE = re.compile(r"\A=([^:\x00-\x1f\x7f]{1,256}):(@[0-9]{1,10})\Z")
_PANE_RE = re.compile(r"\A%[0-9]{1,10}\Z")
_WIN_RE = re.compile(r"\A@[0-9]{1,10}\Z")
_SIZE_RE = re.compile(r"\A([0-9]{1,5})x([0-9]{1,5})\Z")
_INT_RE = re.compile(r"\A[0-9]{1,12}\Z")
_TTY_RE = re.compile(r"\A(?:/dev/)?(ttys[0-9]{1,4})\Z")

# 1 つの pane の行（メモリの中だけ）。session はセッションの名前・path はソケットの道筋（外へ返さない）
_Pane = namedtuple("_Pane", "sock path server_pid server_start pane_id pane_pid win panes size dead zoomed active "
                            "attached session key")
# 会話ごとの補い（JSON と［ターミナルを前へ］の材料・外へは reason と server だけ）。sessions＝その窓が載っている
# セッションの名前の並び（link された窓は 2 つ以上・人が開いている方が先）
_Detail = namedtuple("_Detail", "reason server session path sessions")
_NO_DETAIL = _Detail("", None, None, None, ())
_AMBIGUOUS = object()                # 同じ pid の pane が 2 つのソケットに出た（取り違えない＝結ばない）

_mono = time.monotonic               # 時計（試験が差し替える）
_wall = time.time

# 呼び手（office_server）が渡す材料。reader() -> {"bin_", "env"}（_agents_reader と同じ形）・live(max_age, newer_than) -> Live
# （試験の注入口・reader より先）・tree() -> {pid: Proc}・config() -> dict（office_config.json）・app_pids() -> pid の並び
_SRC_DEFAULT = {"reader": None, "live": None, "tree": None, "config": None, "app_pids": None}
_SRC = dict(_SRC_DEFAULT)

_COND = threading.Condition()
_STATE = {"snap": None, "flight": None, "last": None}
_FOCUS_LOCK = threading.Lock()
_FOCUS = {}                          # 会話 → (最後に select-window を試みた時刻〔monotonic〕, その結果〔試み中は None〕)


class _Snap(object):
    """1 回の地図（メモリの中だけ）。hosts＝公開の形・details と tree は［ターミナルを前へ］と JSON の材料・
    live_ok／live_why＝その回の一覧の読み手の答え（操作の計画は一覧が ok の回の地図からだけ作る）。"""
    __slots__ = ("hosts", "ts", "details", "sockets", "tree", "bin", "why", "live_ok", "live_why")

    def __init__(self, hosts, ts, details, sockets, tree, bin_, why, live_ok=False, live_why="no_reader"):
        self.hosts, self.ts, self.details, self.sockets = hosts, ts, details, sockets
        self.tree, self.bin, self.why = tree, bin_, why
        self.live_ok, self.live_why = live_ok, live_why


def configure(**sources):
    """呼び手が読み手の材料を渡す（知らない名前・呼べない値は ValueError）。返すのは前の設定（試験が戻すため）。"""
    prev = dict(_SRC)
    for name, fn in sources.items():
        if name not in _SRC_DEFAULT or (fn is not None and not callable(fn)):
            raise ValueError("office_hosts.configure: %s" % name)
    _SRC.update(sources)
    return prev


def _reset():
    """使い回しの値・最後の値・間引きの記録を捨てる（試験と、設定を変えた後のため）。"""
    with _COND:
        _STATE.update(snap=None, last=None)
    with _FOCUS_LOCK:
        _FOCUS.clear()


def _home():
    return Path(os.environ.get("OFFICE_HOME") or str(Path.home()))


def _config():
    fn = _SRC["config"]
    if fn is None:
        return {}
    try:
        cfg = fn()
    except Exception:                     # noqa: BLE001 - 設定が読めなければ既定（空）
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _executable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _tmux_bin():
    """tmux の実体の道筋。OFFICE_TMUX_BIN（試験の注入口）＞設定 tmuxBin（絶対の道筋）＞ PATH と既知の置き場。無ければ None。
    設定に書いた道筋が使えなければ None（別の tmux へ黙って替えない）。"""
    override = os.environ.get("OFFICE_TMUX_BIN")
    if override:
        return override if _executable(override) else None
    raw = _config().get("tmuxBin")
    if isinstance(raw, str) and raw.strip():
        path = os.path.expanduser(raw.strip())
        return path if os.path.isabs(path) and _executable(path) else None
    search = os.pathsep.join([p for p in os.environ.get("PATH", "").split(os.pathsep) if p] + list(FIXED_DIRS))
    return shutil.which("tmux", path=search)


def socket_dir():
    """tmux のソケットの置き場。OFFICE_TMUX_DIR（試験の注入口）＞ $TMUX_TMPDIR/tmux-<uid> ＞ /tmp/tmux-<uid>。
    OFFICE_HOME を差した試験・dev で OFFICE_TMUX_DIR が無ければ None＝本物の tmux を見ない。"""
    override = os.environ.get("OFFICE_TMUX_DIR")
    if override:
        return Path(override)
    if os.environ.get("OFFICE_HOME"):
        return None
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / ("tmux-%d" % os.getuid())


def _off(home=None):
    return os.path.lexists(str((home or _home()) / ".claude" / OFF_NAME))


def _sock_class(path):
    return "own" if Path(path).name == TYPE_A_SOCKET else "user"


def _tmux_env():
    """tmux のクライアントの環境（最小・鍵を渡さない・TMUX を渡さない＝宛先は -S の道筋だけで決まる）。"""
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(_home()), "LANG": "en_US.UTF-8", "TERM": "dumb"}


def _tmux(path, cmd, *args, timeout=TMUX_TIMEOUT):
    """tmux へ 1 回だけ命令を出す（tmux の子を起こすのはここだけ）。→ (終了コード, 標準出力) ／打たなかった・起こせなかった
    → (None, "")。打たない物: 許可表に無い命令・そのソケットの種類に許されていない書く命令・宛先の形が違う select-window・
    -p の無い display-message（-p が無いと本人の画面に文が出る）・「#(」を含む引数（tmux の書式で命令が走る）・
    地図のフォルダの外のソケット・止め札のある間の全部。"""
    path = Path(str(path))
    base = socket_dir()
    if base is None or path.parent != base or not _SOCK_RE.match(path.name) or _off():
        return None, ""
    args = tuple(str(a) for a in args)
    if any("#(" in a for a in args):
        return None, ""
    if cmd in READ_COMMANDS:
        if cmd == "display-message" and "-p" not in args:
            return None, ""
    elif _sock_class(path) in WRITE_COMMANDS.get(cmd, ()):
        if cmd == "select-window" and not (len(args) == 2 and args[0] == "-t" and TARGET_RE.match(args[1])):
            return None, ""
    else:
        return None, ""
    bin_ = _tmux_bin()
    if not bin_:
        return None, ""
    try:
        rc, out, _err, why = office_proc.run_capture([bin_, "-S", str(path), cmd] + list(args), timeout,
                                                     _tmux_env(), OUT_LIMIT)
    except Exception:                     # noqa: BLE001 - 照会の失敗は値で返す
        return None, ""
    if why or rc is None:
        return None, ""
    return rc, out.decode("utf-8", "replace")


def _probe(path, timeout):
    """ソケットに connect して生死を見る（読み書きはしない）。→ "alive"・"gone"（無い・断られた＝ECONNREFUSED・ENOENT）・
    "unknown"（時間切れ・権限の誤り・ほかの誤り＝判断できない）。"""
    sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sk.settimeout(max(0.001, timeout))
        sk.connect(str(path))
        return "alive"
    except (ConnectionRefusedError, FileNotFoundError):
        return "gone"
    except OSError:                       # socket.timeout（TimeoutError）・PermissionError・名前の長すぎ など
        return "unknown"
    finally:
        sk.close()


def _sockets(base, deadline):
    """ソケットのフォルダを列挙して connect で生死を見る。→ (生きたソケット [(名前, 道筋)], 判断できなかった名前, why)。
    connect には「締切までの残り」と PROBE_TIMEOUT の短い方を渡す（締切を過ぎた分は判断できない側）。
    why: ""＝読めた（フォルダが無いのも 0 本）・"dir"＝フォルダが読めない・"many"＝上限を超えた。"""
    if base is None:
        return [], [], ""
    try:
        names = os.listdir(str(base))
    except FileNotFoundError:
        return [], [], ""
    except OSError:
        return [], [], "dir"
    alive, unsure, why, uid = [], [], ("many" if len(names) > MAX_ENTRIES else ""), os.getuid()
    for name in sorted(names)[:MAX_ENTRIES]:
        if not _SOCK_RE.match(name):
            continue
        path = base / name
        try:
            info = os.lstat(str(path))
        except FileNotFoundError:
            continue                      # 列挙の後に消えた＝無い
        except OSError:
            unsure.append(name)           # 権限・入出力の誤り＝確かめられない（そのソケットの照会の失敗）
            continue
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid:
            continue
        left = deadline - _mono()
        state = _probe(path, min(PROBE_TIMEOUT, left)) if left > 0 else "unknown"
        if state == "gone":
            continue
        if state != "alive":
            unsure.append(name)
            continue
        if len(alive) >= MAX_SOCKETS:
            why = "many"
            break
        alive.append((name, str(path)))
    return alive, unsure, why


def _parse_panes(name, path, text):
    """list-panes -a -F PANE_FMT の出力 → [_Pane]。1 行でも形が違えば None（形が変わった＝照会の失敗に数える）。"""
    out = []
    for line in str(text or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 11)
        if len(parts) != 12 or len(out) >= MAX_PANES:
            return None
        spid, sstart, pane_id, pane_pid, win, panes, size, dead, zoomed, active, attached, session = parts
        m = _SIZE_RE.match(size)
        if not (_INT_RE.match(spid) and _INT_RE.match(sstart) and _PANE_RE.match(pane_id) and _INT_RE.match(pane_pid)
                and _WIN_RE.match(win) and _INT_RE.match(panes) and m and dead in ("0", "1") and zoomed in ("0", "1")
                and active in ("0", "1") and _INT_RE.match(attached) and session and int(spid) > 0):
            return None
        key = "tmux:%s:%d:%d:%s" % (name, int(spid), int(sstart), pane_id)
        out.append(_Pane(name, path, int(spid), int(sstart), pane_id, int(pane_pid), win, int(panes),
                         (int(m.group(1)), int(m.group(2))), dead == "1", zoomed == "1", active == "1", int(attached),
                         session, key))
    return out


def _hidden(rec):
    """ほかの pane が拡大表示中で、この pane が画面に見えない。"""
    return rec.panes > 1 and rec.zoomed and not rec.active


def _query_sockets(socks, unsure, deadline):
    """生きたソケットごとに list-panes を 1 回（子には「締切までの残り」と TMUX_TIMEOUT の短い方）。生死を判断できなかった
    ソケットと、締切を過ぎて照会できなかったソケットは照会の失敗（最後の値を黙って失わない）。
    → (pane の行, ソケットの一覧〔JSON 用・名前の順〕, 照会に失敗したソケットの名前の集合)。"""
    recs, infos, failed = [], [], set()
    for name in unsure:
        failed.add(name)
        infos.append({"name": name, "own": name == TYPE_A_SOCKET, "ok": False, "server": None, "panes": 0})
    for name, path in socks:
        own = name == TYPE_A_SOCKET
        parsed = None
        left = deadline - _mono()
        if left > 0:
            rc, out = _tmux(path, "list-panes", "-a", "-F", PANE_FMT, timeout=min(TMUX_TIMEOUT, left))
            parsed = _parse_panes(name, path, out) if rc == 0 else None
        if parsed is None:
            failed.add(name)
            infos.append({"name": name, "own": own, "ok": False, "server": None, "panes": 0})
            continue
        recs.extend(parsed)
        server = {"pid": parsed[0].server_pid, "start": parsed[0].server_start} if parsed else None
        infos.append({"name": name, "own": own, "ok": True, "server": server, "panes": len(parsed)})
    infos.sort(key=lambda s: s["name"])
    return recs, infos[:MAX_SOCKETS * 2], failed


def _better(a, b):
    """同じ pane が 2 つのセッションに載っているときの代表: 人が開いているセッション → 名前の小さい方。"""
    return (a.attached <= 0, a.session) < (b.attached <= 0, b.session)


def _pane_index(recs):
    """→ ({key: _Pane}〔代表〕, {pane の pid: _Pane}〔生きている pane だけ〕, {key: その窓が載っているセッションの名前の並び}）。
    pid が 2 つのソケットに出たら _AMBIGUOUS。セッションの並びは人が開いている方が先（同じなら名前の順）＝宛先の候補。"""
    by_key, seen_in = {}, {}
    for rec in recs:
        cur = by_key.get(rec.key)
        if cur is None or _better(rec, cur):
            by_key[rec.key] = rec
        seen_in.setdefault(rec.key, {})
        prev = seen_in[rec.key].get(rec.session)
        seen_in[rec.key][rec.session] = max(prev or 0, rec.attached)
    sessions = {key: tuple(name for name, attached in sorted(names.items(), key=lambda kv: (kv[1] <= 0, kv[0])))
                for key, names in seen_in.items()}
    index = {}
    for rec in by_key.values():
        if rec.dead:
            continue                      # 終わった pane の pid は別のプロセスへ回りうる＝結ばない
        seen = index.get(rec.pane_pid)
        index[rec.pane_pid] = rec if seen is None else _AMBIGUOUS
    return by_key, index, sessions


def _pane_of(tree, pid, index):
    """会話の pid から親を PARENT_DEPTH 段までたどり、最初に当たった pane（なければ None・取り違えうるなら _AMBIGUOUS）。"""
    cur, seen = pid, set()
    for _ in range(PARENT_DEPTH + 1):
        if cur in index:
            return index[cur]
        proc = tree.get(cur)
        if proc is None or cur in seen or proc.ppid <= 1:
            return None
        seen.add(cur)
        cur = proc.ppid
    return None


def _reused(proc, registry, pid):
    """登録簿の procStart と ps の lstart が違う＝pid が別のプロセスへ回った（登録簿が無い・行が無いときは言わない）。"""
    if not registry or pid not in registry:
        return False
    start = registry[pid][1]
    return bool(start) and start != " ".join(str(proc.lstart).split())


def _switching(registry, row):
    """登録簿に有効な sid があって一覧の sid と違う＝その pid の会話が替わる途中（/clear の直後など）。"""
    if not registry or row.pid not in registry:
        return False
    sid = registry[row.pid][0]
    return bool(sid) and bool(_SID_RE.match(sid)) and sid != row.sid


# ── 型 A の台帳（読むだけ）──────────────────────────────────────────────────────────
def ledger_path(home=None):
    return (home or _home()) / ".claude" / "office_hosts" / "ledger.json"


def _read_small(path, limit):
    """リンクを辿らず・FIFO で止まらず、自分の持ち物の通常のファイルだけを limit バイトまで読む。読めなければ None。"""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
            return None
        chunks, size = [], 0
        while size <= limit:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return None if size > limit else b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _clean_entry(entry):
    """台帳の 1 行の写し（形の合う値だけ・本文とパスと環境の鍵は写さない）。"""
    sid, place = entry.get("sid"), entry.get("place")
    out = {"sid": sid if isinstance(sid, str) and _SID_RE.match(sid) else "",
           "place": place if place in LEDGER_PLACES else "app"}
    project = entry.get("project")
    out["project"] = project if isinstance(project, str) and _PROJECT_RE.match(project) else ""
    for name, limit in (("model", 64), ("effort", 32)):
        value = entry.get(name)
        out[name] = value if isinstance(value, str) and len(value) <= limit and value.isprintable() else ""
    flags = entry.get("flags")
    out["flags"] = ([f for f in flags if isinstance(f, str) and 0 < len(f) <= 64 and f.isprintable()][:16]
                    if isinstance(flags, list) else [])
    out["at"] = _finite(entry.get("at"))
    return out


def _finite(value):
    """有限の数ならその浮動小数・それ以外（真偽・文字・浮動小数に収まらない整数・NaN・無限）は 0.0。例外を外へ出さない。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return 0.0
    try:
        out = float(value)
    except (OverflowError, ValueError):
        return 0.0
    return out if math.isfinite(out) else 0.0


def _read_ledger(home=None):
    """台帳 → {key: 行の写し}。無い・空・壊れている・形が違う・版が違う・リンク・FIFO・大きすぎる → {}（落ちない）。
    1 行が思わぬ形で写せなくても、その行だけを捨てる（正常な会話を巻き込まない）。"""
    blob = _read_small(ledger_path(home), LEDGER_MAX)
    if not blob:
        return {}
    try:
        data = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    windows = data.get("windows") if isinstance(data, dict) and data.get("v") == LEDGER_VERSION else None
    if not isinstance(windows, dict):
        return {}
    out = {}
    for key, entry in windows.items():
        if not (isinstance(key, str) and KEY_RE.match(key) and isinstance(entry, dict)):
            continue
        try:
            out[key] = _clean_entry(entry)
        except Exception:                 # noqa: BLE001 - その 1 行だけを捨てる
            continue
    return out


def ledger_get(key):
    """台帳の 1 行（会話の鍵で引く）の写し。無い・台帳が読めないときは None（例外を外へ出さない）。"""
    if not isinstance(key, str) or not KEY_RE.match(key):
        return None
    try:
        entry = _read_ledger().get(key)
    except Exception:                     # noqa: BLE001
        return None
    return None if entry is None else dict(entry, flags=list(entry["flags"]))


def ledger_keys():
    """台帳にある会話の鍵の集合。台帳が無い・空・壊れているときは空（例外を外へ出さない）。"""
    try:
        return frozenset(_read_ledger())
    except Exception:                     # noqa: BLE001
        return frozenset()


# ── 地図 ───────────────────────────────────────────────────────────────────────────
def _live(max_age, newer_than):
    try:
        fn = _SRC["live"]
        if fn is not None:
            return fn(max_age=max_age, newer_than=newer_than)
        reader = _SRC["reader"]
        if reader is None:
            return None
        kw = reader() or {}
        return source_claude_bg.read_live(kw.get("bin_"), kw.get("env"), LIVE_TIMEOUT, max_age, newer_than)
    except Exception:                     # noqa: BLE001 - 読めなければ照会の失敗
        return None


def _tree():
    fn = _SRC["tree"] or source_procs.read_tree
    try:
        tree = fn()
    except Exception:                     # noqa: BLE001
        return None
    return tree if isinstance(tree, dict) else None


def _app_pids():
    fn = _SRC["app_pids"]
    try:
        return tuple(p for p in (fn() if fn else ()) if type(p) is int)
    except Exception:                     # noqa: BLE001
        return ()


def _empty(at, why):
    return _Snap(Hosts(False, at, {}, {}, frozenset()), _wall(), {}, [], None, None, list(why), False,
                 (why or ["error"])[0])


def _last():
    with _COND:
        return _STATE["last"] or {"rows": {}, "unlisted": {}}


def _observed_at(started, live):
    """地図の時刻＝使った観測（一覧・木・tmux）のうち一番古い時刻。木と tmux はこの回に引く（started 以降）ので、
    使い回した古い一覧があればその照会の開始時刻（Live.at）まで下がる。"""
    at = getattr(live, "at", None)
    if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) and at < started:
        return float(at)
    return started


def _kept_unlisted(last, started, keep):
    """最後に確かめた unlisted のうち、keep(sid, key) が真で STALE_MAX 秒より新しい物 → {sid: (key, 確かめた時刻)}。"""
    return {sid: v for sid, v in last["unlisted"].items() if keep(sid, v[0]) and started - v[1] <= STALE_MAX}


def _carry(started, at, ts, why, last, infos, bin_, tree, live_ok, live_why):
    """一覧か木が読めなかった回: 最後の値（STALE_MAX 秒まで）を stale で見せる（ok は偽・最後の値は更新しない）。
    unlisted も確かめた時刻から STALE_MAX 秒までだけ残し、その間は stale に入れる。"""
    rows = {sid: v for sid, v in last["rows"].items() if started - v[2] <= STALE_MAX}
    by_sid = {sid: v[0] for sid, v in rows.items()}
    details = {sid: v[1] for sid, v in rows.items()}
    kept = _kept_unlisted(last, started, lambda sid, key: sid not in by_sid)
    unlisted = {sid: v[0] for sid, v in kept.items()}
    hosts = Hosts(False, at, by_sid, unlisted, frozenset(by_sid) | frozenset(unlisted))
    return _Snap(hosts, ts, details, infos, tree, bin_, why, live_ok, live_why)


def _compute_with(started, max_age, newer_than):
    """地図を 1 回引く（一覧・木・登録簿・ソケット・台帳）。started は照会を始めた時刻（monotonic）。
    一覧の読み手には呼び手の max_age・newer_than をそのまま渡す（会話の行も同じ鮮度で引く）。地図の時刻（Hosts.at）は
    使った観測の一番古い時刻（_observed_at）。ソケットを探して照会する締切は 1 本（QUERY_BUDGET）。"""
    ts = _wall()
    home = _home()
    live = _live(max_age, newer_than)
    tree = _tree()
    off = _off(home)
    bin_ = None if off else _tmux_bin()
    deadline = _mono() + QUERY_BUDGET
    socks, unsure_socks, sock_why = ([], [], "") if (off or not bin_) else _sockets(socket_dir(), deadline)
    recs, infos, failed = _query_sockets(socks, unsure_socks, deadline)
    by_key, index, sessions_of = _pane_index(recs)
    ledger = _read_ledger(home)
    last = _last()
    at = _observed_at(started, live)
    live_ok = live is not None and bool(live.ok)
    live_why = "no_reader" if live is None else (live.why or ("" if live.ok else "bad_row"))
    why = []
    if live is None:
        why.append("live")
    elif not live.ok:
        why.append("live:%s" % (live.why or "bad_row"))
    if tree is None:
        why.append("tree")
    if failed:
        why.append("query")
    if sock_why:
        why.append(sock_why)
    if off:
        why.append("off")
    if live is None or live.why not in ("", "bad_row") or tree is None:
        return _carry(started, at, ts, why, last, infos, bin_, tree, live_ok, live_why)
    registry = source_procs.read_registry(home, [r.pid for r in live.rows])
    apps = _app_pids()
    no_tmux = not off and not bin_         # tmux で確かめるはずの物を、実体が使えずに確かめられない回（照会の失敗の側）
    unsure = bool(failed or sock_why or no_tmux)
    # pane を使う会話（pid）を、鍵を出せるか（dup・使い回し・替わりかけ）と分けて数える＝2 本なら共有
    walks, users = {}, {}
    for row in live.rows:
        if row.pid not in walks:
            rec = _pane_of(tree, row.pid, index) if row.pid in tree else None
            walks[row.pid] = rec
            if rec is not None and rec is not _AMBIGUOUS:
                users.setdefault(rec.key, set()).add(row.pid)
    by_sid, details, stale, cand = {}, {}, set(), {}
    for row in live.rows:
        sid = row.sid
        if sid in by_sid or sid in cand:
            continue
        kind = session_identity.where_label(tree, row.pid, apps)
        proc = tree.get(row.pid)
        unconfirmed = False
        if sid in live.dups:
            reason = "dup"
        elif proc is None:
            reason = "no_proc"
        elif kind == "room":
            reason = "room"
        elif kind != "tmux":
            reason = "not_tmux"
        elif _reused(proc, registry, row.pid):
            reason = "reused"
        elif _switching(registry, row):
            reason, unconfirmed = "switching", True   # 登録簿は別の会話を指す（/clear の途中）＝鍵なし・この回は確かめられない
        elif off:
            reason = "off"
        else:
            rec = walks.get(row.pid)
            if not no_tmux and rec is not None and rec is not _AMBIGUOUS:
                cand[sid] = (kind, rec)
                continue
            if not no_tmux and rec is _AMBIGUOUS:
                reason = "shared"
            elif unsure:
                old = last["rows"].get(sid)
                if old is not None and started - old[2] <= STALE_MAX:
                    by_sid[sid], details[sid] = old[0], old[1]
                    stale.add(sid)
                    continue
                reason, unconfirmed = ("no_tmux", False) if no_tmux else ("query", True)
            else:
                reason = "no_pane"
        by_sid[sid] = HostRow(kind, None, None, False, False, None, None, None)
        details[sid] = _Detail(reason, None, None, None, ())
        if unconfirmed:
            stale.add(sid)
    for sid, (kind, rec) in cand.items():
        shared = len(users.get(rec.key, ())) > 1
        key = None if shared else rec.key
        reason = "shared" if shared else ("hidden" if _hidden(rec) else ("panes" if rec.panes > 1 else ""))
        by_sid[sid] = HostRow(kind, key, rec.sock, rec.sock == TYPE_A_SOCKET, key is not None and key in ledger,
                              rec.win, rec.pane_id, rec.size)
        details[sid] = _Detail(reason, (rec.server_pid, rec.server_start), rec.session, rec.path,
                               sessions_of.get(rec.key, (rec.session,)))
    if live.why == "bad_row":
        # 一覧の形が破れた回＝落ちた行があるかもしれない。前回あってこの回に出なかった行は、正常な引き直しか期限まで stale で残す
        for sid, old in last["rows"].items():
            if sid not in by_sid and started - old[2] <= STALE_MAX:
                by_sid[sid], details[sid] = old[0], old[1]
                stale.add(sid)
    # 台帳にあり pane も在るのに一覧の行がまだ無い会話（sid は台帳の「起こした時の sessionId」）＝by_sid に出さない。
    # そのソケットを確かめられなかった鍵は、最後に確かめた時刻から STALE_MAX 秒まで残して stale に入れる（free と言わせない側）
    listed = {rec.key for _kind, rec in cand.values()}
    alive = {key for key, rec in by_key.items() if not rec.dead}
    seen = {}                             # sid → (key, 確かめた時刻)
    for key, entry in ledger.items():
        sid = entry["sid"]
        if sid and sid not in by_sid and key in alive and key not in listed:
            seen[sid] = (key, started)
    kept = _kept_unlisted(last, started, lambda sid, key: (sid not in by_sid and sid not in seen and key in ledger
                                                           and (bool(sock_why) or no_tmux
                                                                or KEY_RE.match(key).group(1) in failed)))
    unlisted = {sid: v[0] for sid, v in list(seen.items()) + list(kept.items())}
    stale |= set(kept)
    if no_tmux and (ledger or any(r.kind == "tmux" for r in by_sid.values())):
        why.append("no_tmux")                 # 台帳の pane・tmux の会話を確かめるのに tmux が要る＝照会の失敗
    hosts = Hosts(not why, at, by_sid, unlisted, frozenset(stale))
    rows = {}
    for sid, row in by_sid.items():
        if sid not in stale:
            rows[sid] = (row, details[sid], started)
        elif sid in last["rows"]:
            rows[sid] = last["rows"][sid]
    with _COND:
        _STATE["last"] = {"rows": rows, "unlisted": {**seen, **kept}}
    return _Snap(hosts, ts, details, infos, tree, bin_, why, live_ok, live_why)


def _fresh(at, call, max_age, newer_than):
    if newer_than is not None and at < newer_than:
        return False
    if max_age is not None and call - at > max_age:
        return False
    return True


def _get(max_age, newer_than):
    """地図を引く本体（single-flight）。max_age＝表示の古さの許容（秒）・newer_than＝その時刻（monotonic）以降に始めた照会だけ。
    どちらも無ければ呼んだ時刻以降（＝引き直す）。鮮度は地図の時刻（使った観測の一番古い時刻）で見る＝走っている照会を
    待った後も、出来た地図をその時刻で見直す（照会の開始時刻では受け取らない）。例外を外へ出さない。"""
    call = _mono()
    try:
        max_age = None if max_age is None else max(0.0, float(max_age))
    except (TypeError, ValueError):
        max_age = None
    if max_age is None and newer_than is None:
        newer_than = call
    deadline = call + WAIT_MAX
    with _COND:
        while True:
            snap = _STATE["snap"]
            if snap is not None and _fresh(snap.hosts.at, call, max_age, newer_than):
                return snap
            flight = _STATE["flight"]
            if flight is None:
                flight = _STATE["flight"] = {"started": _mono()}
                break
            while _STATE["flight"] is flight:            # 走っている地図の終わりを待つ（同じ照会を 2 本起こさない）
                left = deadline - _mono()
                if left <= 0:
                    return _empty(call, ["busy"])
                _COND.wait(left)
            # 出来た地図を、上の頭で地図の時刻によって見直す（古い一覧から作られていれば自分で引き直す）
    snap = None
    try:
        snap = _compute_with(flight["started"], max_age, newer_than)
    except Exception:                     # noqa: BLE001 - 地図の失敗は値で返す
        snap = None
    finally:
        if snap is None:
            snap = _empty(flight["started"], ["error"])
        with _COND:
            _STATE["snap"] = snap
            _STATE["flight"] = None
            _COND.notify_all()
    return snap


def snapshot(max_age=None, newer_than=None):
    """置き場の地図（計画の正本 4 節 #7）。max_age・newer_than の意味は一覧の読み手（#1）と同じ。
    照会に失敗した回は ok が偽で、確かめられなかった会話は最後の値を stale（Hosts.stale の sid の集合）で返す。"""
    hosts = _get(max_age, newer_than).hosts
    return Hosts(hosts.ok, hosts.at, dict(hosts.by_sid), dict(hosts.unlisted), hosts.stale)


def _one(hosts, session):
    return Hosts(hosts.ok, hosts.at,
                 {session: hosts.by_sid[session]} if session in hosts.by_sid else {},
                 {session: hosts.unlisted[session]} if session in hosts.unlisted else {},
                 frozenset(s for s in hosts.stale if s == session))


def resolve_host(session, newer_than=None):
    """1 会話分の地図（同じ Hosts の形）。newer_than が無ければ呼んだ時刻以降に引き直す（使い回さない）。"""
    return _one(_get(None, newer_than).hosts, session)


def hosts_json(max_age=HOSTS_TTL):
    """GET /api/hosts の本文。office_json には載せない（中継に出ない）。セッションの名前・ps の引数は入れない。"""
    snap = _get(max_age, None)
    hosts = snap.hosts
    out = {}
    for sid, row in hosts.by_sid.items():
        det = snap.details.get(sid) or _NO_DETAIL
        out[sid] = {"kind": row.kind, "key": row.key, "sock": row.sock, "own": bool(row.own),
                    "in_ledger": bool(row.in_ledger),
                    "server": {"pid": det.server[0], "start": det.server[1]} if det.server else None,
                    "win": row.win, "pane": row.pane, "size": list(row.size) if row.size else None,
                    "reason": det.reason, "stale": sid in hosts.stale}
    return {"ts": round(snap.ts, 3), "ok": bool(hosts.ok), "why": list(snap.why or ()),
            "tmux": {"bin": snap.bin, "sockets": [dict(s) for s in snap.sockets]},
            "hosts": out, "unlisted": dict(hosts.unlisted), "peeks": []}


# ── ［ターミナルを前へ］の tmux の枝 ─────────────────────────────────────────────────
def _parse_clients(text):
    """list-clients -F CLIENT_FMT → [(pid, tty, 最後に動いた時刻, セッションの名前)]（形の違う行は飛ばす）。"""
    out = []
    for line in str(text or "").splitlines():
        parts = line.split("\t", 3)
        if len(parts) != 4 or not (_INT_RE.match(parts[0]) and _INT_RE.match(parts[2])) or not parts[3]:
            continue
        m = _TTY_RE.match(parts[1])
        out.append((int(parts[0]), m.group(1) if m else "", int(parts[2]), parts[3]))
    return out


def _app_of(tree, pid):
    """クライアントの pid から親をたどり、最初に当たった .app の道筋（Terminal・Zed など）。無ければ None。"""
    cur, seen = pid, set()
    for _ in range(APP_DEPTH):
        proc = (tree or {}).get(cur)
        if proc is None or cur in seen:
            return None
        head = str(proc.args or "").split(" -", 1)[0]
        i = head.find(".app/Contents/")
        if i > 0 and os.path.isabs(head[:i + 4]):
            return head[:i + 4]
        seen.add(cur)
        cur = proc.ppid
    return None


def _pick_client(clients, sessions, tree):
    """その窓が載っているセッション（候補）のどれかを開いていて、端末のアプリが分かるクライアントのうち、最後に動いた物
    → (アプリ, tty, 宛先にするセッションの名前, クライアントの pid)。link された窓でも、ローカルの端末で開いている方を見落とさない。"""
    best, names = None, set(sessions or ())
    for pid, tty, activity, name in clients:
        if name not in names:
            continue
        app = _app_of(tree, pid)
        if app and (best is None or (activity, pid) > (best[0], best[1])):
            best = (activity, pid, app, tty, name)
    return None if best is None else (best[2], best[3], best[4], best[1])


def _reader_absent():
    """一覧の読み手がそもそも無い・止めてある（OFFICE_AGENTS_CLI=0・実体が無い・材料が無い）。子は起こさずに見る。"""
    if _SRC["live"] is not None:
        return False                      # 試験の注入口＝答えを見て決める
    if os.environ.get("OFFICE_AGENTS_CLI") == "0":
        return True
    reader = _SRC["reader"]
    if reader is None:
        return True
    try:
        bin_ = (reader() or {}).get("bin_")
    except Exception:                     # noqa: BLE001
        return True
    return not bin_ or not os.access(str(bin_), os.X_OK)


def _known(session, now):
    """最後の地図にその会話の行（か unlisted）があり、STALE_MAX 秒より新しい。"""
    last = _last()
    row, item = last["rows"].get(session), last["unlisted"].get(session)
    return ((row is not None and now - row[2] <= STALE_MAX) or (item is not None and now - item[1] <= STALE_MAX))


def focus_plan(session):
    """本人が押した［ターミナルを前へ］の tmux の枝の材料（照会はいつも引き直す＝行動は確かめてから）。
    → None＝tmux の窓の会話でない・止め札・tmux が無い・一覧の読み手が無い（今までの道へ）／
      {"throttled": True, "result": 直前の試みの結果か "pending"}＝同じ会話へ FOCUS_GAP 秒以内（tmux へ何も出さない）／
      {"ok": False, "why": 理由}／{"ok": True, "app", "tty", "path", "target": "=<セッション>:@<窓>", "server", "pane", "key",
      "client": (pid, tty)}。
    窓を選べる条件（docs/hosts.md 8 節）: この回に確かめた（stale でない）・一覧が ok で木もある回の地図・札が tmux・鍵がある・
    理由が FOCUS_REASONS（"" か panes＝分割窓は窓を選ぶ・pane は選ばない・隠れた pane〔hidden〕は選ばない）・型 A でない・
    アプリが分かるクライアントが居る。"""
    if not isinstance(session, str) or not _SID_RE.match(session):
        return None
    now = _mono()
    with _FOCUS_LOCK:
        last = _FOCUS.get(session)
    if last is not None and now - last[0] < FOCUS_GAP:
        return {"throttled": True, "result": last[1] or "pending"}   # 未確定の間は成功と言わない
    if _reader_absent():
        # 一覧の読み手がそもそも無い＝ソケットも ps も探さずに分岐する（既知の行は確かめられない＝断る・ほかは今までの道）
        return {"ok": False, "why": "stale"} if _known(session, now) else None
    snap = _get(None, now)
    hosts = snap.hosts
    row, det = hosts.by_sid.get(session), snap.details.get(session)
    if session in hosts.stale:
        return {"ok": False, "why": "stale"}           # 前回の行を引き継いだ会話は、今までの道（近さの照合）へも落とさない
    if not snap.live_ok:
        if row is None and snap.live_why in LIVE_ABSENT:
            return None                                # 一覧の読み手がそもそも無い＝tmux に触れない今までの道
        return {"ok": False, "why": "query"}           # 一覧の形が破れた・読めない回の地図からは操作の計画を作らない
    if snap.tree is None:
        return {"ok": False, "why": "query"}           # プロセスの木が無い＝分類できない（「行が無い」と分けて断る）
    if row is None or det is None:
        return None
    if row.kind == "room":
        return {"ok": False, "why": "room"}
    if row.kind != "tmux" or det.reason in ("off", "no_tmux"):
        return None
    if not row.key:
        return {"ok": False, "why": det.reason or "no_pane"}   # 鍵の無い会話（共有の pane など）へは打たない
    if det.reason not in FOCUS_REASONS or not (det.path and det.server and row.win and row.pane):
        return {"ok": False, "why": det.reason or "no_pane"}
    if row.own:
        return {"ok": False, "why": "own"}
    rc, out = _tmux(det.path, "list-clients", "-F", CLIENT_FMT)
    if rc != 0:
        return {"ok": False, "why": "query"}
    client = _pick_client(_parse_clients(out), det.sessions or (det.session,), snap.tree)
    if client is None:
        return {"ok": False, "why": "no_client"}
    target = "=%s:%s" % (client[2], row.win)
    if not TARGET_RE.match(target):
        return {"ok": False, "why": "target"}
    return {"ok": True, "app": client[0], "tty": client[1], "path": det.path, "target": target,
            "server": tuple(det.server), "pane": row.pane, "key": row.key, "client": (client[3], client[1])}


def _pair(value):
    return isinstance(value, (tuple, list)) and len(value) == 2


def select_window(session, plan):
    """本人が押した［ターミナルを前へ］の select-window を 1 回だけ打つ（同じ会話へは FOCUS_GAP 秒に 1 回）。打つ直前に
    読み取り（list-panes -t <宛先>・list-clients）で、同じサーバー・同じ窓に同じ pane が在って隠れていないこと、選んだ
    クライアント（pid と tty）がまだ同じセッションを開いていることを確かめ、どれか違えば打たない。
    → "ok"・"failed"（打てなかった・tmux が断った）・"changed"（窓かクライアントが替わった＝打たなかった）・
      間引いた回は直前の試みの結果（試みが確定していない間は "pending"＝成功と言わない）。"""
    plan = plan or {}
    now = _mono()
    with _FOCUS_LOCK:
        last = _FOCUS.get(session)
        if last is not None and now - last[0] < FOCUS_GAP:
            return last[1] or "pending"
        for old in [s for s, v in _FOCUS.items() if now - v[0] >= FOCUS_GAP]:
            del _FOCUS[old]
        _FOCUS[session] = (now, None)
    result = "failed"
    path, target = str(plan.get("path") or ""), str(plan.get("target") or "")
    m = TARGET_RE.match(target)
    server, client = plan.get("server"), plan.get("client")
    if m and _sock_class(path) in WRITE_COMMANDS["select-window"] and _pair(server) and _pair(client):
        rc, out = _tmux(path, "list-panes", "-t", target, "-F", PANE_FMT)
        recs = _parse_panes(Path(path).name, path, out) if rc == 0 else None
        same = any(r.server_pid == server[0] and r.server_start == server[1] and r.pane_id == plan.get("pane")
                   and r.win == m.group(2) and not r.dead and not _hidden(r) for r in recs or ())
        if same:
            rc, out = _tmux(path, "list-clients", "-F", CLIENT_FMT)
            same = rc == 0 and any(c[0] == client[0] and c[1] == client[1] and c[3] == m.group(1)
                                   for c in _parse_clients(out))
        if not same:
            result = "changed"
        else:
            rc, _out = _tmux(path, "select-window", "-t", target)
            result = "ok" if rc == 0 else "failed"
    with _FOCUS_LOCK:
        cur = _FOCUS.get(session)
        if cur is not None and cur[0] == now:
            _FOCUS[session] = (now, result)
    return result
