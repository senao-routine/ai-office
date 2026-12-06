# -*- coding: utf-8 -*-
"""Codex CLI の SQLite メタデータを employee へ変換するアダプタ。

一覧は DB のメタデータと、表示するスレッドの rollout 末尾にあるモデル設定を使う。
R113-B（本人裁定 2026-10-08）: スマホのセッション画面（E2EE 封書 kind:"term"・dialogRelay ON のとき）だけ
会話の行を読む＝source_codex_rollout（読み取り専用・一覧と同じパスの閉じ込め・伏字）。
残留した inProgress は開始時刻で失効させ、子は親の minions にだけ数える。
R144-M3-S2b-1: read_locks＝書き手の印（~/.codex/thread-writer-locks/<スレッド>.lock）を開いているプロセス（判定の Codex の側）。
"""
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections import namedtuple
from contextlib import closing
from pathlib import Path

try:
    import office_common
    import office_proc
except ModuleNotFoundError:  # importlib でファイルを直接読む場合
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_common
        import office_proc
    finally:
        del sys.path[0]

STATE_FILE = ".codex/state_5.sqlite"
HISTORY_FILE = ".codex/thread_history_1.sqlite"
ROLLOUT_DIRS = (".codex/sessions", ".codex/archived_sessions")
SETTINGS_TAIL_BYTES = 64 * 1024
_SETTINGS_CACHE = {}  # 表示中の rollout パス → ((inode, size, mtime_ns), settings)
SHOW_WINDOW = 3 * 3600
# `codex exec`（委譲・レビューの一発仕事）は終わったらオフィスに居ない。実測 2026-09-07:
# 直近3時間の thread 91 件のうち 77 件が exec で、最終更新の中央値が 86 分前だった＝そのまま出すと
# オフィスが「終わった仕事の幽霊」で埋まる。対話セッション（cli/vscode）は 3 時間のまま。
EXEC_WINDOW = 30 * 60
TURN_ALIVE = 1800
VERB = {
    "commandExecution": ("実行中", "running"),
    "fileChange": ("編集中", "editing"),
    "agentMessage": ("報告中", "reporting"),
    "reasoning": ("考え中…", "thinking"),
    "mcpToolCall": ("スキル実行中", "using a tool"),
    "imageGeneration": ("画像を生成中", "generating image"),
}
# office の表示用・指示用の両規則を満たす。ID は加工して衝突させない。
_SESSION_RE = re.compile(r"[A-Za-z0-9-]{8,64}")
# R144-M3-S2a「新しく始める」の候補（ローカル専用）: 人が開いた画面の会話だけ（14 日の大半は codex exec の自動実行＝候補の枠を埋めない）。
# originator は TUI・Desktop（exec は codex_exec）・thread_source は user（サブエージェント・自動の仕事を外す）
_HUMAN_ORIGINATORS = ("Codex Desktop", "codex-tui", "codex_work_desktop")
TARGETS_SCAN = 400               # 畳む前に読む cwd の上限（新しい順）
# 候補から外す置き場: 一時の置き場の下と、worktree の根（親か祖父が worktrees）＝自動の仕事の跡
TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders")
_WORKTREE_DIRS = frozenset({"worktrees", ".worktrees"})


def confined_rollout_path(raw, home):
    """rollout_path → 閉じ込めの中の実ファイル（resolve 済み）。外・名前違い・通常ファイルでない＝None。"""
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        return None
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not (real.name.startswith("rollout-") and real.suffix == ".jsonl" and real.is_file()):
        return None
    for root in _roots(home):
        if real != root and real.is_relative_to(root):
            return real
    return None


def _roots(home):
    """許可の根（~/.codex/sessions・archived_sessions）の実体。R113-B-S3: 根そのもの（と ~/.codex）がリンクなら使わない＝安全側。
    根を resolve した実体だけで比べると、根が外（鍵の置き場・/ など）を指すリンクのとき、その先の rollout-*.jsonl を「配下」と
    誤って読む。だから「ホームの実体＋sub」と「根を resolve した実体」が一致する根だけを使う（ホームそのもののリンクは許す）。"""
    try:
        base = home.resolve(strict=True)
    except (OSError, RuntimeError):
        return []
    out = []
    for sub in ROLLOUT_DIRS:
        try:
            root = (home / sub).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if root == base / sub and root.is_dir():
            out.append(root)
    return out


def _text(value):
    return value if isinstance(value, str) else ""


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _tokens(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _prepare(db, trace):
    db.row_factory = sqlite3.Row
    if trace is not None:
        db.set_trace_callback(trace)
    db.execute("PRAGMA query_only=1")
    db.execute("BEGIN")


def _tail_settings(path):
    """行の境界確認を含めて末尾 64 KiB だけを読む。"""
    settings = {}
    for raw in office_common.tail_lines_exact(path, SETTINGS_TAIL_BYTES, boundary_in_window=True):
        if b'"turn_context"' not in raw and b'"thread_settings_applied"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        payload = row.get("payload") if isinstance(row, dict) else None
        if not isinstance(payload, dict):
            continue
        if row.get("type") == "turn_context":
            settings.update(office_common.model_settings(payload.get("model"), payload.get("effort")))
        elif row.get("type") == "event_msg" and payload.get("type") == "thread_settings_applied":
            applied = payload.get("thread_settings")
            if isinstance(applied, dict):
                settings.update(office_common.model_settings(applied.get("model"), applied.get("reasoning_effort")))
    return settings


def _scratch_roots():
    """「一時の置き場」の根。本番は TEMP_ROOTS と今の一時フォルダ。試験だけが環境変数 OFFICE_SCRATCH_ROOTS（os.pathsep 区切りの
    絶対パス）で差し替える＝チェックアウトが /tmp や /private/var/folders の下にあっても、正常系のフォルダと除外の対象を分けられる。"""
    override = os.environ.get("OFFICE_SCRATCH_ROOTS")
    if override is not None:
        return tuple(os.path.normpath(p) for p in override.split(os.pathsep) if os.path.isabs(p))
    return TEMP_ROOTS + (os.path.realpath(tempfile.gettempdir()),)


def scratch_folder(path):
    """一時の置き場の下（_scratch_roots）か、worktree の根の中（親か祖父が worktrees）なら True。道筋だけを見る。"""
    norm = os.path.normpath(path)
    if any(norm == root or norm.startswith(root.rstrip("/") + "/") for root in _scratch_roots()):
        return True
    return any(name in _WORKTREE_DIRS for name in Path(norm).parts[-3:-1])


def local_projects(home, id_for_cwd, limit=24):
    """「新しく始める」の候補と、その projectId の引き当て（R144-M3-S2a・ローカル専用＝結果の cwd を API・office_json・中継へ出さない）。
    人が使った Codex の会話（originator が TUI・Desktop かつ thread_source が user）の cwd だけを、cwd で畳んで新しい順に limit 件まで。
    絶対パスでない・実在しないフォルダ・一時の置き場・worktree の根の中は外す。列（thread_source・originator）の無い表は空
    （人の利用と自動の実行を見分けられない＝候補にしない）。→ [{"projectId", "name", "at"（最後の更新の秒）, "cwd"}]"""
    state = Path(home) / STATE_FILE
    if not state.is_file():
        return []
    try:
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            _prepare(db, None)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(threads)")}
            if not {"cwd", "updated_at", "thread_source", "originator"} <= columns:
                return []
            marks = ",".join("?" for _ in _HUMAN_ORIGINATORS)
            rows = db.execute(f"""
                SELECT cwd, MAX(updated_at) AS at FROM threads
                WHERE thread_source = 'user' AND originator IN ({marks})
                GROUP BY cwd ORDER BY at DESC LIMIT ?
            """, (*_HUMAN_ORIGINATORS, TARGETS_SCAN)).fetchall()
    except (sqlite3.DatabaseError, OSError, ValueError):
        return []
    out, seen = [], set()
    for row in rows:
        cwd = row["cwd"]
        if not isinstance(cwd, str) or not cwd or "\x00" in cwd or not os.path.isabs(cwd):
            continue
        cwd = os.path.normpath(cwd)
        if scratch_folder(cwd) or not os.path.isdir(cwd):
            continue
        pid = id_for_cwd(cwd)
        if pid in seen:
            continue
        seen.add(pid)
        out.append({"projectId": pid, "name": os.path.basename(cwd) or cwd, "at": _number(row["at"]), "cwd": cwd})
        if len(out) >= limit:
            break
    return out


def read_rows(home, now=None, trace=None):
    """非本文列だけを読む。trace は両接続の set_trace_callback に渡す。

    threads / edges は dict のリスト、turns / last_item_type は thread id を
    キーとする辞書。now を省略すると現在時刻を使う。読み取りは各 DB 内で
    同じスナップショットを使い、WAL の確定済みデータも参照する。
    """
    now = time.time() if now is None else now
    state = Path(home) / STATE_FILE
    history = Path(home) / HISTORY_FILE
    if not state.is_file() or not history.is_file():
        return None, {"connected": False, "reason": "missing"}
    try:
        # as_uri はパス中の空白・?・# もエスケープする。immutable は使わない。
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=0.2)) as db:
            _prepare(db, trace)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(threads)")}
            rollout_col = "rollout_path" if "rollout_path" in columns else "NULL AS rollout_path"
            threads = [dict(row) for row in db.execute(f"""
                SELECT id, updated_at, source, cwd, git_branch, tokens_used,
                       archived, agent_nickname, name, {rollout_col}
                FROM threads
                WHERE archived = 0 AND updated_at >= ?
                ORDER BY id
            """, (now - SHOW_WINDOW,))]
            edges = [dict(row) for row in db.execute("""
                SELECT parent_thread_id, child_thread_id, status
                FROM thread_spawn_edges
            """)]
        turns = {}
        last_item_type = {}
        with closing(sqlite3.connect(history.resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=0.2)) as db:
            _prepare(db, trace)
            for thread in threads:
                thread_id = thread["id"]
                turn = db.execute("""
                    SELECT thread_id, turn_id, rollout_ordinal, status,
                           started_at, completed_at
                    FROM thread_turns
                    WHERE thread_id = ?
                    ORDER BY rollout_ordinal DESC, turn_id DESC
                    LIMIT 1
                """, (thread_id,)).fetchone()
                if turn is None:
                    continue
                turns[thread_id] = dict(turn)
                item = db.execute("""
                    SELECT item_type
                    FROM thread_items
                    WHERE thread_id = ? AND turn_id = ?
                    ORDER BY created_at_ms DESC, rollout_ordinal DESC, item_id DESC
                    LIMIT 1
                """, (thread_id, turn["turn_id"])).fetchone()
                if item is not None:
                    last_item_type[thread_id] = item["item_type"]
    except (sqlite3.DatabaseError, OSError):
        # OperationalError（ロック・列欠損）に加え、壊れた DB も未接続扱い。
        return None, {"connected": False, "reason": "locked-or-schema"}
    return {"threads": threads, "edges": edges, "turns": turns,
            "last_item_type": last_item_type}, {"connected": True}


def parse_codex(threads, edges, turns, last_item_type, now, lang="ja"):
    """read_rows の行を変換する純関数。入力を変更せず、IO もしない。

    children は表示した親に紐づく open な子の合計。子自身の表示窓とは
    独立して edge を数え、同じ親子の重複は数えない。
    """
    children = {}
    for edge in edges:
        if edge.get("status") == "open":
            parent = _text(edge.get("parent_thread_id"))
            child = _text(edge.get("child_thread_id"))
            if parent and child:
                children.setdefault(parent, set()).add(child)
    employees = []
    for thread in threads:
        thread_id = _text(thread.get("id"))
        session = "cx-" + thread_id
        source = _text(thread.get("source"))
        updated = _number(thread.get("updated_at"))
        window = EXEC_WINDOW if source == "exec" else SHOW_WINDOW
        if (thread.get("archived", 0) != 0 or updated < now - window
                or source.startswith("{") or not _SESSION_RE.fullmatch(session)):
            continue
        turn = turns.get(thread_id) or {}
        started = _number(turn.get("started_at"))
        completed = _number(turn.get("completed_at"))
        state = "resting"
        if turn.get("status") == "inProgress" and started > 0 and now - started < TURN_ALIVE:
            state = "working"
        elif (turn.get("status") == "completed" and completed > 0
              and now - completed < TURN_ALIVE and source != "exec"):
            # 2026-09-08: **`exec` はターンが終わったらプロセスごと消えている**。
            # `waiting`（指示待ち）にすると `listening=True` になり、オフィスが
            # 「ここに指示を送れます」と言うが `codex queue` は届かない＝嘘になる。
            # 実測: 監査ワークフローを1本回しただけで、終わった exec が 52 体
            # 「指示待ち」で並び、対話セッションが埋もれた。
            # 対話（cli/vscode）は人が座っているので waiting のままでよい。
            state = "waiting"
        verb = VERB.get(last_item_type.get(thread_id), ("作業中", "working"))[lang == "en"]
        name = _text(thread.get("name"))
        employees.append({
            "session": session,
            "cwd": _text(thread.get("cwd")),
            "branch": _text(thread.get("git_branch")),
            "title": name,
            "age": int(now - max(updated, started, completed)),
            "mtime": updated,
            "state": state,
            "kind": {"working": "tool", "waiting": "said", "resting": "idle"}[state],
            "verb": verb,
            "target": "",
            "feed": [verb],
            "skills": [],
            "minions": len(children.get(thread_id, ())),
            "pending": False,
            "listening": state != "resting",
            "lastSaid": "",
            "lastOrder": "",
            "question": "",
            "approvalMin": 0,
            "stuckTool": "",
            "dept": name or _text(thread.get("agent_nickname")) or "Codex",
            "role": source,
            "vendor": "codex",
            "tokens": _tokens(thread.get("tokens_used")),
        })
    return employees, {"connected": True, "n": len(employees),
                       "children": sum(employee["minions"] for employee in employees)}


def codex_employees(home, now, lang="ja"):
    """指定 HOME のメタデータを employee へ変換する（config 判定は呼出側）。"""
    global _SETTINGS_CACHE
    rows, meta = read_rows(home, now=now)
    if rows is None:
        return [], meta
    employees, meta = parse_codex(**rows, now=now, lang=lang)
    paths = {"cx-" + t["id"]: t["rollout_path"] for t in rows["threads"] if isinstance(t["id"], str)}
    previous = _SETTINGS_CACHE
    current = {}
    for employee in employees:
        try:
            path = confined_rollout_path(paths.get(employee["session"]), Path(home))
            if path is not None:
                stat = path.stat()
                stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
                entry = current.get(path) or previous.get(path)
                if entry is None or entry[0] != stamp:
                    entry = (stamp, _tail_settings(path))
                current[path] = entry
                employee.update(entry[1])
        except OSError:
            continue
    _SETTINGS_CACHE = current
    return employees, meta


# ── R144-M3-S2b-1: 書き手の印（判定の Codex の側・正本= docs/session-identity.md の 5 節・14 節）──────────────────────────
# 印＝$HOME/.codex/thread-writer-locks/<スレッド id>.lock。印のファイルがあるだけでは生きている証拠にならない＝開いているプロセスで見る。
# lsof の実物の形（U9・tests/fixtures/live/lsof_marks.json・server/cli_attest.json の lsof）: 開かれていない印も無い印も終了コード 1・
# 無い印だけ標準エラーが出る・混ぜると 1 でも開いている物は出る（終了コードだけでは区別できない）・n は実の道筋・フィールドは NUL で区切る。
# だから存在する印にだけ lsof を渡し（実の道筋で照らす）、0 と 1 を正常、標準エラーが出たら「読めていない」（ok が偽＝判定は unknown/query）。
# 他プロセスの環境は読まない（I6）・子の環境は最小・stdin は DEVNULL・上限時間つき（office_proc.run_capture）。
Locks = namedtuple("Locks", "ok why at holders held_by_pid")
LOCK_DIR = (".codex", "thread-writer-locks")
LSOF_ARGV = ("/usr/sbin/lsof", "-nP", "-w", "-F", "pcn0", "--")
LSOF_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C", "LC_ALL": "C"}
LOCKS_TIMEOUT = 1.5                      # 判定の内訳（3.1.3「lsof 1.5 秒」）
LOCKS_MAX = 16                           # 1 回に照らす印の上限
LSOF_MAX_BYTES = 256 * 1024
_THREAD_RE = re.compile(r"\A[A-Za-z0-9-]{8,64}\Z")
_run_lsof = office_proc.run_capture      # 子を起こす口（試験はここを差し替える＝実物の lsof を起こさない）


def parse_lsof(text):
    """`lsof -F pcn0` の出力 → {実の道筋: (pid, …)}（フィールドは NUL・組は改行で区切る＝tools/probe_cli.parse_lsof_f0 と同じ読み方）。
    純関数・読めない行は飛ばす。"""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    out, pid = {}, None
    for line in str(text or "").split("\n"):
        for field in line.split("\0"):
            if not field:
                continue
            tag, val = field[0], field[1:]
            if tag == "p":
                pid = int(val) if val.isdigit() else None
            elif tag == "n" and pid is not None:
                out.setdefault(val, set()).add(pid)
    return {path: tuple(sorted(pids)) for path, pids in out.items()}


def _locks_failed(why, at, ids):
    return Locks(False, why, at, {t: () for t in ids}, {})


def read_locks(home, thread_ids, pids=None, timeout=LOCKS_TIMEOUT):
    """スレッドの書き手の印を開いているプロセス → Locks(ok, why, at, holders{スレッド: (pid,…)}, held_by_pid{pid: (スレッド,…)})。
    例外を外へ出さない。at＝照会を始めた時刻（monotonic）。印の無いスレッドは持ち主なし（lsof に渡さない）。
    why: ""・bad_id（id の形が違う）・too_many・no_cli・timeout・too_big・error・exit（終了コードが 0・1 でない）・
    stderr（存在する印だけを渡したのに標準エラーが出た＝読めていない）。pids を渡せば held_by_pid をその pid に絞る
    （引くのは印の名前で照らす 1 通りだけ＝pid で引く形は実物の採取が無いので作らない）。"""
    at = time.monotonic()
    ids = tuple(dict.fromkeys(t for t in (thread_ids or ()) if isinstance(t, str)))
    if any(not _THREAD_RE.match(t) for t in ids):
        return _locks_failed("bad_id", at, ())
    if len(ids) > LOCKS_MAX:
        return _locks_failed("too_many", at, ids)
    base = Path(home).joinpath(*LOCK_DIR)
    marks = {}
    for t in ids:
        path = str(base / (t + ".lock"))
        try:
            os.stat(path)                             # 存在の確かめ（リンクは辿る＝下の実の道筋と同じ扱い）
            real = os.path.realpath(path)             # lsof の n は実の道筋（シンボリックリンクを解いた形）
        except (FileNotFoundError, NotADirectoryError):
            continue                                  # 印が無い＝誰も開いていない（存在しないパスは lsof に渡さない＝U9）
        except (OSError, ValueError):                 # 親のアクセス拒否など＝「無い」と取り違えない（見直し 1 回目）
            return _locks_failed("error", at, ids)
        marks[t] = real
    if not marks:
        return Locks(True, "", at, {t: () for t in ids}, {})
    try:
        rc, out, err, why = _run_lsof([*LSOF_ARGV, *sorted(set(marks.values()))], timeout, LSOF_ENV, LSOF_MAX_BYTES)
    except Exception:                                 # noqa: BLE001 - 読み手は例外を外へ出さない
        return _locks_failed("error", at, ids)
    if why:
        return _locks_failed(why, at, ids)
    if rc not in (0, 1):                              # 1 は「開いていない印が混じる」でも返る（開いている物は出る）
        return _locks_failed("exit", at, ids)
    if bytes(err or b"").strip():
        return _locks_failed("stderr", at, ids)
    opened = parse_lsof(out)
    holders = {t: opened.get(marks[t], ()) if t in marks else () for t in ids}
    held = {}
    for t, owners in holders.items():
        for pid in owners:
            if pids is None or pid in pids:
                held.setdefault(pid, []).append(t)
    return Locks(True, "", at, holders, {pid: tuple(ts) for pid, ts in held.items()})
