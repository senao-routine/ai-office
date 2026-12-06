# -*- coding: utf-8 -*-
"""プロセスの木（ps の 1 回の読み）の形と、木から引く関数（R144-M3・正本= docs/session-identity.md の 3 節）。

S0a: Proc（木の 1 行）・parse_ps（ps の出力 → 木）・expected_rows（純関数）。
S1a: read_tree（ps を 1 回）・unlisted_candidates（純関数）・read_args（出口 B〔S4〕だけが使う 1 本の全文）・
     観測の数のための read_registry・registry_mismatches・orphan_inbox_waits・candidate_shape。子は office_proc.run_capture で起こす。
S2b-1: starting（起動中の証人・純関数）・read_registry_live（生きた登録簿の veto）＝判定 session_identity.verdict の free の前の証人。
カナリアの数え方（2026-11-24）: expected_rows は tty を問わず、空白を含む道筋の claude も読む（claude_rest）。
掟: 種類は args の先頭語の basename で決める（ps の comm 列は 16 字で切れ、tmux のサーバーが「bi」になる）／
expected_rows だけは claude_rest で「最初の「 -」より前の basename」も読む（Proc.name の意味は変えない）／
他プロセスの環境は読まない／args は先頭 ARGS_MAX 字までをメモリの中だけで使い、API・診断・ログに出さない
（ここから外へ返すのは pid・数・閉じた記号だけ）／登録簿は <pid>.json を名前で開くだけ（一覧も *.key も開かない）。
"""
import calendar
import json
import os
import stat
import sys
from collections import namedtuple
from pathlib import Path

try:
    import office_proc
except ModuleNotFoundError:  # importlib でファイルを直接読む場合
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_proc
    finally:
        del sys.path[0]

# 木の 1 行。木（Tree）は {pid: Proc} の dict。lstart は TZ=UTC・C ロケールの「曜 月 日 時:分:秒 年」（空白は詰めて比べる）。
Proc = namedtuple("Proc", "pid ppid tty lstart name args")

# S1a の read_tree が起こす形（ここが正本）。lstart は登録簿の procStart と同じ UTC・英語の綴りで読む
# （ロケールが日本語だと「月 11/ 2 …」に変わる＝C ロケールを必ず渡す）。
PS_ARGV = ("/bin/ps", "-axww", "-o", "pid=,ppid=,tty=,lstart=,args=")
PS_ENV = {"TZ": "UTC", "LC_ALL": "C", "LANG": "C", "PATH": "/usr/bin:/bin"}
ARGS_MAX = 400
NO_TTY = frozenset(("??", "", "-"))
CLAUDE_NAMES = frozenset(("claude", "claude.exe"))
# expected_rows から外す物: 部屋（Remote Control）の本体・Chrome 連携の口と、会話でないサブコマンドと、1 回きりの旗
NOT_SESSION_FLAGS = frozenset(("--spawn", "--chrome-native-host"))
NOT_SESSION_SUBCOMMANDS = frozenset((
    "remote-control", "agents", "attach", "logs", "stop", "respawn", "rm",
    "mcp", "plugin", "daemon", "auth", "doctor", "update"))
# 1 回きりで終わる旗（常駐と道具が tty なしで起こす `claude --version`・`--help` など）＝会話でない
ONE_SHOT_FLAGS = frozenset(("--version", "-v", "--help", "-h"))
# 裏の会話のプロセス（U15・2026-11-27 に実物で確かめた形・expected_rows だけの除外）: 会話 1 本＝claude bg-spare（tty あり・一覧の
# background の行の pid）とその親の claude bg-pty-host（tty なし）・daemon は予備の 1 組（tty なし）も起こす＝どれも interactive の行ではない
# （数えるとカナリアが裏の会話 1 本で +4 になる）。一覧に載らない候補（_candidate）の表には入れない＝tty の bg-spare は一覧の行に載っている
# 間だけ候補から外れる（載らずに 15 秒たてば止める側）。
BG_SESSION_SUBCOMMANDS = frozenset(("bg-spare", "bg-pty-host"))


def proc_name(args):
    """args の先頭語の basename（空なら ""）。"""
    words = str(args or "").split(None, 1)
    return os.path.basename(words[0]) if words else ""


def has_tty(proc):
    return proc.tty not in NO_TTY


def parse_ps(text):
    """`PS_ARGV` の出力 → {pid: Proc}。純関数・読めない行は飛ばす（例外を外へ出さない）。

    1 行＝pid ppid tty 曜 月 日 時刻 年 args（lstart は 5 語）。args は ARGS_MAX 字で切る。"""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    tree = {}
    for line in str(text or "").splitlines():
        parts = line.split(None, 8)
        if len(parts) < 8:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if pid < 0 or ppid < 0:
            continue
        args = parts[8] if len(parts) > 8 else ""
        tree[pid] = Proc(pid, ppid, parts[2], " ".join(parts[3:8]), proc_name(args), args[:ARGS_MAX])
    return tree


def claude_rest(args):
    """claude／claude.exe の実行ファイルの後ろの語の並び（tuple）。claude でなければ None。純関数（expected_rows の読み方）。

    実行ファイルは、先頭語の basename（proc_name）か、最初の「 -」より前の部分の basename で読む（道筋に空白を含む
    実行ファイル＝デスクトップアプリの中の会話は先頭語の basename が「Application」になる。前例= session_identity._is_app）。
    サブコマンドと旗はこの後ろの語で見る（空白の道筋の切れ端を語 1 と取り違えない）。Proc.name の意味は変えない
    （_candidate・unlisted_candidates・where_label は先頭語の basename のまま＝別の数え方）。"""
    text = str(args or "")
    words = text.split()
    if not words:
        return None
    if os.path.basename(words[0]) in CLAUDE_NAMES:
        return tuple(words[1:])
    head, sep, tail = text.partition(" -")
    if os.path.basename(head.strip()) not in CLAUDE_NAMES:
        return None
    return tuple(("-" + tail).split()) if sep else ()


def _session_like(proc):
    """claude／claude.exe（tty の有無と道筋の空白を問わない）で、部屋の本体・Chrome 連携の口・会話でないサブコマンド・
    1 回きりの旗でない物。"""
    rest = claude_rest(proc.args)
    if rest is None:
        return False
    if rest and rest[0] in NOT_SESSION_SUBCOMMANDS:
        return False
    if rest[:1] and rest[0] in BG_SESSION_SUBCOMMANDS:     # 裏の会話のプロセス（U15）＝interactive の行ではない
        return False
    skip = NOT_SESSION_FLAGS | ONE_SHOT_FLAGS
    return not any(word.split("=", 1)[0] in skip for word in rest)


def expected_rows(tree):
    """ps 側の「あるべき interactive の行」の pid の集合（一覧の interactive の行数と比べる 1 本だけの数え方）。

    claude／claude.exe（tty の有無を問わない・空白を含む道筋も＝claude_rest）から、部屋の本体（サブコマンド
    remote-control・`--spawn`）と `--chrome-native-host` と会話でないサブコマンドと 1 回きりの旗（`--version`・`-v`・
    `--help`・`-h`）と裏の会話のプロセス（サブコマンド `bg-spare`・`bg-pty-host`＝U15）を除く。部屋の子（`--print --sdk-url`）・
    `--remote-control` 付きの対話・tty なしの `-p`（launchd が起こす物）・デスクトップアプリの中の会話（tty なし・道筋に空白）は含む。"""
    return frozenset(pid for pid, proc in (tree or {}).items() if _session_like(proc))


# ── R144-M3-S1a ─────────────────────────────────────────────────────────────────────
TREE_TIMEOUT = 1.0                        # ps 1 回の上限（判定は全体 5 秒の内訳＝ps 1 秒・3.1.3）
PS_MAX_BYTES = 16 * 1024 * 1024           # ps -axww の出力の上限（引数の最長は 4 万字を超える＝2MB では足りない）
ARGS_FULL_MAX = 4096                      # read_args（出口 B）が読む 1 本の全文の上限（超えたら None＝cannot_reproduce）
YOUNG_SEC = 15.0                          # これより若い候補は起動直後の窓（starting が扱う）＝unlisted に数えない
# unlisted_candidates の除外表（expected_rows とは別の数え方・名前も混ぜない＝3.1.3 の ①）。-p は --print の短い形
CANDIDATE_SKIP_FLAGS = frozenset(("--print", "-p", "--sdk-url", "--spawn", "--chrome-native-host"))
RESUME_FLAGS = frozenset(("--resume", "-r", "--continue", "-c"))
# 診断に出す候補の引数の形（閉じた記号だけ・引数の語をそのまま出さない＝人の文になりうる）
OTHER_SUBCOMMANDS = ("config", "install", "migrate-installer", "setup-token")
CANDIDATE_SHAPES = ("resume", "other") + OTHER_SUBCOMMANDS
REGISTRY_DIR = (".claude", "sessions")
REGISTRY_MAX = 1024 * 1024
SHELL_NAMES = frozenset(("bash", "sh", "zsh", "dash"))
INBOX_WAIT_SCRIPT = "office-inbox-wait.sh"
_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                       "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def read_tree(timeout=TREE_TIMEOUT):
    """ps を 1 回（PS_ARGV・PS_ENV＝UTC・C ロケール）読んで木 {pid: Proc} を返す。読めなければ None。例外を外へ出さない。"""
    try:
        rc, out, _err, why = office_proc.run_capture(PS_ARGV, timeout, PS_ENV, PS_MAX_BYTES)
    except Exception:                     # noqa: BLE001
        return None
    if why or rc != 0:
        return None
    return parse_ps(out)


def lstart_epoch(lstart):
    """ps の lstart（TZ=UTC・C ロケールの「曜 月 日 時:分:秒 年」）→ epoch 秒。読めなければ None。ロケールに依らない。"""
    try:
        _wday, mon, day, hms, year = str(lstart).split()
        hour, minute, sec = (int(x) for x in hms.split(":"))
        return float(calendar.timegm((int(year), _MONTHS[mon], int(day), hour, minute, sec, 0, 0, 0)))
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def _flag_names(words):
    names = set()
    for word in words:
        if word == "--":
            break
        if word.startswith("-"):
            names.add(word.split("=", 1)[0])
    return names


def _candidate(proc):
    """tty 付きの対話の候補の claude（除外表に当たらない物）。"""
    if proc.name not in CLAUDE_NAMES or not has_tty(proc):
        return False
    words = proc.args.split()
    if len(words) > 1 and words[1] in NOT_SESSION_SUBCOMMANDS:
        return False
    return not (_flag_names(words[1:]) & CANDIDATE_SKIP_FLAGS)


def unlisted_candidates(tree, rows, now):
    """ps に居る tty 付きの interactive 候補の claude のうち、一覧の行に載っていない物の pid（3.1.3 の ①・純関数）。

    起動して YOUNG_SEC 秒以上たつのに行に無い物。interactive の行が 0 本なら、候補は若さを問わず全部（候補が居るのに行が 0＝
    形の変化の疑い）。返した物が 1 本でもある回は、どの会話も `free` と言わない（判定は S1c 以降）。now は epoch 秒（time.time()）。
    expected_rows とは別の数え方（部屋の子・--print の物は候補にしない）＝名前も混ぜない。"""
    tree = tree if isinstance(tree, dict) else {}
    rows = tuple(rows or ())
    listed = {getattr(r, "pid", None) for r in rows}
    has_interactive = any(getattr(r, "kind", "") == "interactive" for r in rows)
    out = []
    for pid, proc in tree.items():
        if pid in listed or not _candidate(proc):
            continue
        if has_interactive:
            started = lstart_epoch(proc.lstart)
            if started is not None and now - started < YOUNG_SEC:
                continue                  # 起動直後の窓（読めない lstart は古い側＝止める側に倒す）
        out.append(pid)
    return tuple(sorted(out))


def candidate_shape(proc):
    """候補の引数の形 → 閉じた記号（CANDIDATE_SHAPES）。引数の語は返さない（人の文になりうる）。"""
    words = str(getattr(proc, "args", "") or "").split()
    rest = []
    for word in words[1:]:
        if word == "--":
            break
        rest.append(word)
    if rest and rest[0] in OTHER_SUBCOMMANDS:
        return rest[0]
    if _flag_names(rest) & RESUME_FLAGS:
        return "resume"
    return "other"


def parse_args_text(text):
    """`ps -ww -o args= -p <pid>` の出力 → 語の並び（空白で割る）。空・2 行以上・ARGS_FULL_MAX 字を超える物は None。純関数。"""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    if not isinstance(text, str):
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    line = lines[0].strip()
    if len(line) > ARGS_FULL_MAX:
        return None
    return tuple(line.split())


def read_args(pid, timeout=TREE_TIMEOUT):
    """1 本の引数の全文（出口 B〔S4〕だけが使う・メモリの中だけ）。読めない・長すぎる・pid が不正なら None。"""
    if type(pid) is not int or pid <= 0:
        return None
    argv = ("/bin/ps", "-ww", "-o", "args=", "-p", str(pid))
    try:
        rc, out, _err, why = office_proc.run_capture(argv, timeout, PS_ENV, ARGS_FULL_MAX * 4 + 64)
    except Exception:                     # noqa: BLE001
        return None
    if why or rc != 0:
        return None
    return parse_args_text(out)


def read_registry(home, pids):
    """登録簿 $HOME/.claude/sessions/<pid>.json を、渡した pid の分だけ名前で開く（一覧も *.key も開かない・リンクは辿らない）。

    返す: {pid: (sessionId, procStart の空白を詰めた形)}（読めて形の合う物だけ）。登録簿のフォルダが無ければ None
    （登録簿の無い版＝食い違いに数えない・3.1.6）。中の他の項目は読み捨てる。"""
    base = Path(home).joinpath(*REGISTRY_DIR)
    try:
        if not base.is_dir():
            return None
    except OSError:
        return None
    out = {}
    for pid in sorted({p for p in (pids or ()) if type(p) is int and p > 0}):
        blob = _read_small(base / ("%d.json" % pid))
        if blob is None:
            continue
        try:
            entry = json.loads(blob.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            continue
        if not isinstance(entry, dict):
            continue
        sid, start = entry.get("sessionId"), entry.get("procStart")
        out[pid] = (sid if isinstance(sid, str) else "", " ".join(start.split()) if isinstance(start, str) else "")
    return out


def _read_small(path):
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > REGISTRY_MAX:
            return None
        chunks, size = [], 0
        while size <= REGISTRY_MAX:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return None if size > REGISTRY_MAX else b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def registry_mismatches(rows, tree, registry):
    """interactive の行と登録簿の食い違い → {pid: "missing"|"sid"|"start"}（純関数）。

    registry が None（登録簿の無い版）なら {}。木に居ない pid（照会と ps の間に終わった）は見ない。"""
    if registry is None:
        return {}
    tree = tree if isinstance(tree, dict) else {}
    out = {}
    for row in rows or ():
        if getattr(row, "kind", "") != "interactive":
            continue
        proc = tree.get(row.pid)
        if proc is None:
            continue
        entry = registry.get(row.pid)
        if entry is None:
            out[row.pid] = "missing"
        elif entry[0] != row.sid:
            out[row.pid] = "sid"
        elif entry[1] != " ".join(proc.lstart.split()):
            out[row.pid] = "start"
    return out


# ── R144-M3-S2b-1: free と言う前の証人（起動中のプロセス・生きた登録簿）＝正本 docs/session-identity.md の 3 節・14 節 ──────
# 起動中の証人: 引数に会話の id を持つのに、まだ一覧の行にも書き手の印にも載っていない claude・codex（行が載るまでの 1.5〜7.4 秒の窓・F3）。
# /clear の後は引数の id が古い＝既に行のある pid（とロックを持つ pid）は見ない。args は ARGS_MAX 字で切った物＝その先の id は見えない
# （見落としは 15 秒後に unlisted_candidates が拾う）。時刻・cwd・名前は見ない（I1）。
CLAUDE_ID_FLAGS = frozenset(("--resume", "-r", "--session-id"))    # 値に会話の id を取る claude の旗（--fork-session つきも止める側）
CODEX_ID_SUBCOMMANDS = frozenset(("resume", "fork"))                # 位置引数に会話の id を取る codex のサブコマンド
CODEX_NAMES = frozenset(("codex",))
# codex の大域の旗のうち値を取る物（サブコマンドを探すときに値を飛ばす・session_identity の場所の札と同じ表）
CODEX_VALUE_FLAGS = frozenset(("-c", "--config", "-m", "--model", "-p", "--profile", "-s", "--sandbox", "-a",
                               "--ask-for-approval", "-C", "--cd", "-i", "--image", "--enable", "--disable",
                               "--add-dir", "--local-provider"))


def _claude_targets(words):
    """claude の実行ファイルの後ろの語 → 旗の値に書かれた会話の id の集合（--resume X・-r X・--session-id X・--resume=X）。"""
    out = set()
    for i, word in enumerate(words):
        if word == "--":
            break
        flag, eq, value = word.partition("=")
        if flag not in CLAUDE_ID_FLAGS:
            continue
        if eq:
            out.add(value)
        elif i + 1 < len(words):
            out.add(words[i + 1])
    return out


def _codex_positionals(words):
    """codex の語の並び（先頭は実行ファイル）→ [(語の位置, 位置引数)]（値を取る大域の旗の値は飛ばす・-- より後ろは見ない）。"""
    out, i = [], 1
    while i < len(words):
        word = words[i]
        if word == "--":
            break
        if word.startswith("-"):
            i += 2 if ("=" not in word and word in CODEX_VALUE_FLAGS) else 1
            continue
        out.append((i, word))
        i += 1
    return out


def _codex_resumes(words, sid):
    """codex の位置引数の resume・fork（exec resume も）より後ろの語のどれかが sid か（止める側に倒す・見直し 1 回目）。
    サブコマンドの後ろと exec の後ろの旗の値の表は持たない＝exec の -o <ファイル> などの値を id と取り違えて見落とさない
    （後ろの語を全部見る）。値の表 CODEX_VALUE_FLAGS は場所の札と共有＝大域の旗の値を飛ばす所だけに使う（むやみに広げない）。"""
    at = next((i for i, word in _codex_positionals(words) if word in CODEX_ID_SUBCOMMANDS), None)
    return at is not None and sid in words[at + 1:]


def starting(kind, sid, tree, live=None, locks=None):
    """会話 sid を引数に持って起動している最中のプロセスの pid（3.1.8 の unknown/starting_elsewhere・純関数・例外を外へ出さない）。

    kind が claude: claude／claude.exe（claude_rest の読み方）で、旗 --resume・-r・--session-id の値が sid の物。
    kind が codex: codex（先頭語の basename）で、resume・fork（exec resume も）のサブコマンドより後ろの語のどれかが sid の物。
    一覧の行の pid（live.rows）と、書き手の印を持つ pid（locks.held_by_pid）は除く＝もう載っている物は起動中でない。
    木が無い・読めない形は None（呼び手は「起動中が無い」と読まない＝free と言わない）。"""
    try:
        if not isinstance(sid, str) or not sid or not isinstance(tree, dict):
            return None
        listed = {getattr(r, "pid", None) for r in (getattr(live, "rows", ()) or ())}
        listed |= set((getattr(locks, "held_by_pid", None) or {}).keys())
        out = []
        for pid, proc in tree.items():
            if pid in listed:
                continue
            if kind == "claude":
                words = claude_rest(proc.args)
                hit = words is not None and sid in _claude_targets(words)
            elif kind == "codex":
                hit = proc.name in CODEX_NAMES and _codex_resumes(str(proc.args or "").split(), sid)
            else:
                hit = False
            if hit:
                out.append(pid)
        return tuple(sorted(out))
    except Exception:                     # noqa: BLE001 - 読めない形は「起動中なし」と言わない（None＝呼び手が止める）
        return None


def read_registry_live(home, tree):
    """生きた登録簿の会話の集合（3.1.6 の veto＝free と言う前に見る・判定の必須にしない）。純関数でない（登録簿を名前で開く）。

    開くのは ps の木の「あるべき interactive の行」（expected_rows）の pid の <pid>.json だけ（一覧も *.key も開かない）。
    残すのは procStart（空白を詰めた形）が ps の lstart と一致する項目の sessionId だけ（pid の使い回しの項目は生きていない）。
    木が無い・登録簿のフォルダが無い（登録簿の無い版）なら None＝veto を使わない（agents と ps の 2 源で動く）。"""
    if not isinstance(tree, dict):
        return None
    registry = read_registry(home, sorted(expected_rows(tree)))
    if registry is None:
        return None
    out = set()
    for pid, (sid, start) in registry.items():
        proc = tree.get(pid)
        if proc is not None and sid and start and start == " ".join(str(proc.lstart).split()):
            out.add(sid)
    return frozenset(out)


def script_name(proc):
    """シェルが走らせているスクリプトの basename（シェルでなければ ""）。"""
    if getattr(proc, "name", "") not in SHELL_NAMES:
        return ""
    for word in proc.args.split()[1:]:
        if not word.startswith("-"):
            return os.path.basename(word)
    return ""


def orphan_inbox_waits(tree):
    """親が 1（launchd）に替わった受信待機 hook の本数（R-9・F27）。純関数。"""
    tree = tree if isinstance(tree, dict) else {}
    return sum(1 for proc in tree.values() if proc.ppid == 1 and script_name(proc) == INBOX_WAIT_SCRIPT)
