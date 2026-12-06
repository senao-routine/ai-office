# -*- coding: utf-8 -*-
"""Claude Code の公式状態で transcript 由来の推測を補うアダプタ。

対話セッションは jobs に載らないため agents --json も扱う。resume 起動では
sessionId / resumeSessionId / transcript の stem の3キーで同じ job を突合する。
本文（intent、fan.label、output、dispatch 等）は参照せず、短い detail と
許可したメタデータだけを返す。ファイル/CLI の取得と純粋な変換を分離する。
"""
import copy
import json
import math
import os
import re
import sys
import threading
import time
from collections import namedtuple
from datetime import datetime
from pathlib import Path

try:
    import office_proc
    import source_procs
except ModuleNotFoundError:  # importlib でファイルを直接読む場合
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_proc
        import source_procs
    finally:
        del sys.path[0]

ALLOWED_STATES = ("working", "blocked", "done", "failed", "stopped")
_AGENTS_CACHE = {}
_BG_FIELDS = ("id", "name", "nameSource", "state", "tempo", "detail",
              "inFlight", "fan", "template")

# ── R144-M3-S0a: 一覧（claude agents --json）の形と純関数 parse_live ─────────────────────
# 契約の正本= docs/session-identity.md／実物の形= tests/fixtures/live/agents.json（契約テスト= tests/test_live_contract.py）。
# CLI を起こす read_live（single-flight・max_age／newer_than）は S1a が足した（下の read_live）。
# Row.startedAt は秒。S1b で parse_agents_json はこの parse_live の薄い写しになった（形の読みはここの 1 本）。
Row = namedtuple("Row", "pid sid kind status waitingFor startedAt cwd name")
Live = namedtuple("Live", "ok why at rows bad ledger dups unknown_kind unknown_kind_sids")
LIVE_MAX_BYTES = office_proc.OUT_MAX      # 子の出力の上限（run_capture と同じ値）。超えたら too_big
LIVE_WAITING_MAX = 40                     # waitingFor は CLI の自由文＝短く切って持つ
_UUID_RE = re.compile(r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")
# 一覧の行の鍵（実物の形＝tests/fixtures/live/agents.json と公式の文書の項目）。ここに無い鍵が出た行は「形の変化（鍵の新種）」として
# 数だけ数える（門 G1 の b）。background の pid・status は動いている間だけ付く（U15・2026-11-27 に実物で確かめた・waitingFor は未観測）。
KNOWN_ROW_KEYS = {
    "interactive": frozenset(("kind", "pid", "sessionId", "startedAt", "cwd", "name", "status", "waitingFor")),
    "background": frozenset(("kind", "id", "state", "sessionId", "startedAt", "cwd", "name",
                             "pid", "status", "waitingFor")),
}


def _decode(raw):
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            return None
    return raw


def _text(value):
    # str(dict) で未知の本文を露出しない。
    return value if isinstance(value, str) else ""


def _integer(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        number = int(value)
        if isinstance(value, float) and number != value:
            return 0
        return max(0, number)
    except (ValueError, OverflowError):
        return 0


def _epoch(value):
    """ISO 時刻、epoch 秒、公式 roster/agents のミリ秒を秒へ揃える。"""
    try:
        if isinstance(value, str):
            normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
            number = datetime.fromisoformat(normalized).timestamp()
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if number >= 100_000_000_000:
                number /= 1000
        else:
            return 0.0
        return number if math.isfinite(number) and number > 0 else 0.0
    except (ValueError, OverflowError, OSError):
        return 0.0


def parse_job_state(raw, now, lang="ja"):
    """読み取り済み JSON から許可した job メタデータだけを作る純関数。

    plan.md #23: `detail` は外部の bg 管理プロセスが**自己申告する自由文**で、
    AI Office の言語設定（lang）を経由しない。本人が言語を English に切り替えても、
    このセルだけ日本語（または他言語）が残る＝UIの他の部分と食い違う静かな嘘になる。
    自由文を翻訳する手段は無い＝**言語を合わせられないなら出さない**（嘘より無言）。
    この外部プロセスの慣習は ja 固定文言のため、lang=="ja" のときだけ通す。"""
    raw = _decode(raw)
    if not isinstance(raw, dict):
        return None
    state = raw.get("state")
    session_id = _text(raw.get("sessionId"))
    if state not in ALLOWED_STATES or not session_id.strip():
        return None
    in_flight = raw.get("inFlight")
    if not isinstance(in_flight, dict):
        in_flight = {}
    kinds = in_flight.get("kinds")
    if not isinstance(kinds, list):
        kinds = []
    fan = {"shell": 0, "todo": 0, "running": 0, "done": 0}
    entries = raw.get("fan")
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        if kind in ("shell", "todo"):
            fan[kind] += 1
        started = _epoch(entry.get("startedAt"))
        done = _epoch(entry.get("doneAt"))
        if done > 0:
            fan["done"] += 1
        elif kind == "todo" and started > 0:
            fan["running"] += 1
    link = _text(raw.get("linkScanPath"))
    updated = _epoch(raw.get("updatedAt"))
    return {
        "id": _text(raw.get("daemonShort")),
        "state": state,
        "detail": _text(raw.get("detail"))[:200] if lang == "ja" else "",
        "tempo": _text(raw.get("tempo")),
        "inFlight": {
            "tasks": _integer(in_flight.get("tasks")),
            "queued": _integer(in_flight.get("queued")),
            "kinds": [kind for kind in kinds if isinstance(kind, str)],
        },
        "fan": fan,
        "tokens": _integer(raw.get("tokens")),
        "name": _text(raw.get("name")),
        "nameSource": _text(raw.get("nameSource")),
        "sessionId": session_id,
        "resumeSessionId": _text(raw.get("resumeSessionId")),
        "transcriptStem": Path(link).stem if link else "",
        "cwd": _text(raw.get("cwd")),
        "template": _text(raw.get("template")),
        "createdAt": _epoch(raw.get("createdAt")),
        "updatedAt": updated,
        "age": now - updated,
    }


def parse_roster(raw, starts=False):
    """roster の有効な worker 行だけを返す。dispatch は参照しない。
    starts=True のときだけ procStart（起動時刻の字・数）も写す（R144-M3-S2b-1 の裏のセッションの veto＝bg_live_sids だけが使う）。"""
    raw = _decode(raw)
    if not isinstance(raw, dict) or not isinstance(raw.get("workers"), dict):
        return {}
    result = {}
    for short, worker in raw["workers"].items():
        if not isinstance(short, str) or not short.strip() or not isinstance(worker, dict):
            continue
        pid = _integer(worker.get("pid"))
        session_id = _text(worker.get("sessionId"))
        if not pid or not session_id.strip():
            continue
        result[short] = {
            "pid": pid, "sessionId": session_id,
            "cwd": _text(worker.get("cwd")),
            "startedAt": _epoch(worker.get("startedAt")),
        }
        if starts:
            start = worker.get("procStart")
            result[short]["procStart"] = start if isinstance(start, (str, int, float)) and not isinstance(start, bool) else ""
    return result


def parse_agents_json(raw):
    """一覧（claude agents --json）→ sessionId で引ける overlay の索引。parse_live の薄い写し（R144-M3-S1b）。

    形の読みは parse_live の 1 本（2 か所に持たない）。master の旧い版は state と pid の両方を求め、実物の一覧
    （interactive の行は state を持たない・background の行は pid を持たない）を 0 件に落としていた。
    索引に入るのは parse_live が rows に残す行（pid と sid の取れた行＝interactive と、動いている background）。
    interactive は state を問わない。形の契約を破った行も pid と sid が取れれば入れる（表示は続ける・parse_live と同じ）。
    pid の無い background（止まった台帳）は待ちも pid も持たない＝overlay に渡す物が無い（parse_live が ledger に数える）。
    写すのは kind・pid・status・waiting（waitingFor〔40 字まで〕か status が waiting）・cwd・startedAt だけ。
    名前は索引に入れない＝overlay が employees へ写しようがない（中継の許可リストの name に会話から作られた文を載せない）。
    同じ sid の行が 2 本あれば後の行を採る（旧い版と同じ）。"""
    result = {}
    for row in parse_live(raw).rows:
        result[row.sid] = {
            "kind": row.kind, "pid": row.pid, "status": row.status,
            "waiting": bool(row.waitingFor) or row.status == "waiting",
            "cwd": row.cwd, "startedAt": row.startedAt,
        }
    return result


def _positive_int(value):
    """正の整数だけを返す（bool・小数・文字列は 0）。"""
    return value if type(value) is int and value > 0 else 0


def _live_failed(why, at):
    return Live(False, why, at, (), 0, 0, frozenset(), 0, frozenset())


def parse_live(raw, at=0.0):
    """`claude agents --json` の出力（str・bytes・読み取り済みの list）→ Live。純関数・例外を外へ出さない。

    形の契約（実物＝interactive の行は全部が pid・uuid の sessionId・整数〔ミリ秒〕の startedAt を持つ。
    pid が無いのは止まった裏のジョブの台帳〔background〕の行だけ）:
      interactive の行が 3 つのどれかを欠く・オブジェクトでない要素がある → bad に数え ok=False・why="bad_row"
        （判定は拒否・表示は続ける＝pid と sid が取れた行は rows に残す）
      background の行: pid があれば rows（動いている裏のセッション）・無ければ ledger（数だけ）
      kind がどちらでもない行 → unknown_kind に数えて除外（bad にしない）・sid が取れれば unknown_kind_sids
    at は呼び手が測った時刻（monotonic）をそのまま入れる（この関数は時計を読まない）。"""
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > LIVE_MAX_BYTES:
            return _live_failed("too_big", at)
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            return _live_failed("not_json", at)
    if isinstance(raw, str):
        if len(raw) > LIVE_MAX_BYTES or len(raw.encode("utf-8", "replace")) > LIVE_MAX_BYTES:
            return _live_failed("too_big", at)
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return _live_failed("not_json", at)
    if not isinstance(raw, list):
        return _live_failed("not_list", at)
    rows, bad, ledger, unknown_kind, unknown_sids, seen = [], 0, 0, 0, set(), {}
    for item in raw:
        if not isinstance(item, dict):
            bad += 1
            continue
        kind = item.get("kind")
        sid = _text(item.get("sessionId"))
        pid = _positive_int(item.get("pid"))
        if kind not in ("interactive", "background"):
            unknown_kind += 1
            if sid.strip():
                unknown_sids.add(sid)
            continue
        if kind == "interactive":
            started = item.get("startedAt")
            if not (pid and _UUID_RE.match(sid) and type(started) is int and started > 0):
                bad += 1
        elif not pid:
            ledger += 1
            continue
        if not pid or not sid.strip():
            if kind == "background":
                bad += 1                     # pid はあるのに sid が無い裏の行＝形が変わった合図
            continue
        rows.append(Row(pid, sid, kind, _text(item.get("status")),
                        _text(item.get("waitingFor"))[:LIVE_WAITING_MAX],
                        _epoch(item.get("startedAt")), _text(item.get("cwd")), _text(item.get("name"))))
        seen[sid] = seen.get(sid, 0) + 1
    dups = frozenset(sid for sid, count in seen.items() if count > 1)
    return Live(bad == 0, "" if bad == 0 else "bad_row", at, tuple(rows), bad, ledger, dups,
                unknown_kind, frozenset(unknown_sids))


def unknown_kind_block(live):
    """知らない種類の行が `free` を止める範囲 → (全会話を止める, 止める sid の集合)。純関数。

    sid の取れた行はその会話だけ・sid の取れない行が 1 本でもある回はどの会話も `free` と言わない（3.1.3 の ④）。
    Live は sid の取れない行の数を持たないので「知らない種類の行の数 > sid の数」で見る（同じ sid の 2 行も全部を止める側に倒す＝安全側）。
    表示と他の判定は止めない（bad にしない）。"""
    try:
        sids = frozenset(live.unknown_kind_sids or ())
        return int(live.unknown_kind or 0) > len(sids), sids
    except (AttributeError, TypeError, ValueError):
        return False, frozenset()


def interactive_count(data):
    """読み取り済みの一覧の interactive の行の数（形の契約を破った行も数える）。純関数。"""
    if not isinstance(data, list):
        return 0
    return sum(1 for item in data if isinstance(item, dict) and item.get("kind") == "interactive")


def unknown_keys(data):
    """KNOWN_ROW_KEYS に無い鍵を持つ行（interactive・background）の数＝形の変化の合図。鍵の名前は返さない。純関数。"""
    if not isinstance(data, list):
        return 0
    n = 0
    for item in data:
        if isinstance(item, dict):
            known = KNOWN_ROW_KEYS.get(item.get("kind"))
            if known is not None and any(key not in known for key in item):
                n += 1
    return n


# ── R144-M3-S1a: 一覧の読み手（1 本）──────────────────────────────────────────────────
# read_live(bin_, env, timeout, max_age, newer_than) は claude agents --json を single-flight で 1 本だけ起こす。
# 表示は max_age（最後の照会がその秒数以内ならそれを使う）・判定は newer_than（その時刻〔monotonic〕以降に始まった照会の結果だけ）。
# どちらも無ければ「呼んだ時刻以降」＝新しい照会。キャッシュはプロセスごと（実体の道筋と環境ごと）。
# 実体の道筋と環境は呼び手から受ける（source_* は office_server を import しない＝デーモンは _claude_bin()・_child_env を渡す）。
_LIVE_COND = threading.Condition()
_LIVE_STATE = {}                 # (bin, env) → {"entry": {"live", "data"} | None, "flight": {"started"} | None}
_LIVE_OBSERVER = [None]          # 常駐だけが入れる（S1a の観測）。本物の照会の後に (live, sec, data) で呼ぶ・例外は握る
_WAIT_SLACK = 2.0                # 走っている照会を待つ上限＝timeout＋これ（それを超えたら timeout として返す・新しく起こさない）


def set_live_observer(fn):
    """本物の照会（キャッシュでない・待ち合わせでない）の後に呼ぶ関数を入れる（None で外す）。fn は速く返すこと。"""
    _LIVE_OBSERVER[0] = fn


def _live_key(bin_, env):
    return (str(bin_ or ""), tuple(sorted((str(k), str(v)) for k, v in (env or {}).items())))


def _fresh(at, call, max_age, newer_than):
    if newer_than is not None and at < newer_than:
        return False
    if max_age is not None and call - at > max_age:
        return False
    return True


def _decode_output(out):
    """子の標準出力（bytes）→ (読み取り済みの JSON, why)。"""
    if len(out) > LIVE_MAX_BYTES:
        return None, "too_big"
    try:
        return json.loads(out.decode("utf-8")), ""
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "not_json"


def _run_query(bin_, env, timeout, started):
    """claude agents --json を 1 回起こして {"live", "data", "sec"} を作る（data は exit 0 で JSON として読めたときだけ）。"""
    try:
        rc, out, _err, why = office_proc.run_capture([bin_, "agents", "--json"], timeout, env, LIVE_MAX_BYTES)
    except Exception:                     # noqa: BLE001 - 読み手は例外を外へ出さない
        rc, out, why = None, b"", "error"
    data = None
    if why == "no_cli":
        live = _live_failed("no_cli", started)
    elif why in ("timeout", "too_big"):
        live = _live_failed(why, started)
    elif why or rc != 0:
        live = _live_failed("exit", started)       # 終了コードが 0 でない（読みの途中の失敗も exit に数える）
    else:
        data, bad = _decode_output(out)
        live = _live_failed(bad, started) if bad else parse_live(data, started)
    return {"live": live, "data": data, "sec": time.monotonic() - started}


def _fetch(bin_, env, timeout=5.0, max_age=None, newer_than=None):
    """read_live の本体（single-flight）。返すのは {"live": Live, "data": 読み取り済みの JSON か None}。例外を外へ出さない。"""
    call = time.monotonic()
    if os.environ.get("OFFICE_AGENTS_CLI") == "0":
        return {"live": _live_failed("disabled", call), "data": None}
    if not bin_ or not os.access(str(bin_), os.X_OK):
        return {"live": _live_failed("no_cli", call), "data": None}
    if max_age is None and newer_than is None:
        newer_than = call
    key = _live_key(bin_, env)
    try:
        timeout = max(0.0, float(timeout))
    except (TypeError, ValueError):
        timeout = 5.0
    deadline = call + timeout + _WAIT_SLACK
    with _LIVE_COND:
        while True:
            state = _LIVE_STATE.setdefault(key, {"entry": None, "flight": None})
            entry = state["entry"]
            if entry is not None and _fresh(entry["live"].at, call, max_age, newer_than):
                return entry
            flight = state["flight"]
            if flight is None:
                flight = state["flight"] = {"started": time.monotonic()}
                break
            joinable = _fresh(flight["started"], call, max_age, newer_than)
            while state["flight"] is flight:            # 走っている照会の終わりを待つ（同じ照会を 2 本起こさない）
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"live": _live_failed("timeout", call), "data": None}
                _LIVE_COND.wait(left)
            if joinable and state["entry"] is not None:
                return state["entry"]
    result = None
    try:
        result = _run_query(bin_, env, timeout, flight["started"])
    except Exception:                     # noqa: BLE001 - 読み手は例外を外へ出さない（下で exit として置く）
        result = None
    finally:
        entry = {"live": (result or {}).get("live") or _live_failed("exit", flight["started"]),
                 "data": (result or {}).get("data")}
        with _LIVE_COND:
            state["entry"] = entry
            state["flight"] = None
            _LIVE_COND.notify_all()
    observer = _LIVE_OBSERVER[0]
    if observer is not None and result is not None:
        try:
            observer(entry["live"], result["sec"], entry["data"])
        except Exception:                 # noqa: BLE001 - 観測の失敗で読み手を止めない
            pass
    return entry


def read_live(bin_, env, timeout=5.0, max_age=None, newer_than=None):
    """`claude agents --json` を読んで Live を返す（docs/session-identity.md の 2 節）。例外を外へ出さない。

    bin_・env は呼び手が渡す実体の道筋と最小の環境（鍵を渡さない）。max_age（秒）＝表示用の古さの許容。
    newer_than（monotonic）＝判定用＝その時刻以降に始まった照会の結果だけ。どちらも無ければ呼んだ時刻以降の照会。
    why: disabled（OFFICE_AGENTS_CLI=0）・no_cli・timeout・exit・too_big・not_json・not_list・bad_row。at＝照会を始めた時刻。"""
    return _fetch(bin_, env, timeout, max_age, newer_than)["live"]


def _read_json(path):
    try:
        return _decode(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None


class BgIndex:
    """3キーの辞書と job 一覧。衝突したキーは updatedAt の新しい方を採る。

    record の任意の roster キーには、その job に対応する安全な worker 情報を
    添える。overlay はこの情報から CLI がない場合の PID を補う。
    """

    def __init__(self, records, roster):
        self.records = records
        self.roster = roster
        self._by_key = {}
        for record in records:
            for field in ("sessionId", "resumeSessionId", "transcriptStem"):
                key = record[field]
                current = self._by_key.get(key)
                if key and (current is None or record["updatedAt"] > current["updatedAt"]):
                    self._by_key[key] = record

    def lookup(self, session_id_or_stem):
        return self._by_key.get(session_id_or_stem)


def bg_index(home, now, show_window=3 * 3600, lang="ja"):
    """job の状態ファイルと roster のみを読む（transcript/timeline は読まない）。"""
    claude = Path(home) / ".claude"
    roster = parse_roster(_read_json(claude / "daemon" / "roster.json"))
    records = []
    try:
        paths = sorted((claude / "jobs").glob("*/state.json"))
    except OSError:
        paths = []
    for path in paths:
        record = parse_job_state(_read_json(path), now, lang)
        if (record is None or record["updatedAt"] <= 0
                or record["updatedAt"] < now - show_window):
            continue
        worker = roster.get(record["id"])
        if worker and worker["sessionId"] in (
                record["sessionId"], record["resumeSessionId"], record["transcriptStem"]):
            record["roster"] = dict(worker)
        records.append(record)
    return BgIndex(records, roster)


# ── R144-M3-S2b-1: 裏のセッションの veto（計画 3.1.7・正本= docs/session-identity.md の 14 節）──────────────────────────
# U15（2026-11-27・CLI 2.1.321・実物で 3 回）: 生きている裏の会話の行は pid を持つ（起こして 0.1〜1.2 秒から・state が done／blocked でも
# claude stop まで）＝判定は elsewhere/bg。起こした直後の約 1 秒だけ行に pid が無く state が working＝その間は roster の worker（pid が
# 生きていて procStart が ps の lstart と一致）と jobs の state working（更新が新しい）が同じ sid を指す＝この veto で unknown/bg_live。
# claude stop の後は行に pid が無く・roster から worker が消え・jobs は done のまま古くなる＝veto は外れる（free）。
# roster の procStart は UTC の lstart の綴り（ps は PS_ENV＝TZ=UTC で読む）。止める証拠は 1 つで足りる（I2）＝読めない起動時刻は止める側。
# jobs の時刻は veto にだけ使う（持ち主は決めない）。
BG_WORKING_FRESH = 240.0                  # overlay と同じ「working で更新が新しい」の秒


def _proc_start_sec(value):
    """roster の procStart（ISO の UTC・ミリ秒の数・ps の lstart の綴り）→ 秒（整数）。読めなければ None。"""
    sec = _epoch(value) if value not in ("", None) else 0.0
    if not sec and isinstance(value, str) and value:
        sec = source_procs.lstart_epoch(value) or 0.0
    return int(sec) if sec else None


def bg_live(workers, records, tree, now):
    """裏のセッションが動いているかもしれない会話の sid の集合（free と言わない会話）。純関数・例外を外へ出さない。
      roster の worker（parse_roster(starts=True)）: pid が ps の木に居て、procStart が ps の lstart と秒まで一致（読めない
        procStart・lstart は止める側）。pid が木に居ない worker は数えない（終わった worker）
      jobs の記録（bg_index の records）: state が working で、更新が BG_WORKING_FRESH 秒以内（sessionId・resumeSessionId・
        transcriptStem の 3 つの鍵を全部）"""
    out = set()
    try:
        tree = tree if isinstance(tree, dict) else {}
        for worker in (workers or {}).values():
            proc = tree.get(worker.get("pid"))
            if proc is None:
                continue
            want, have = _proc_start_sec(worker.get("procStart")), source_procs.lstart_epoch(proc.lstart)
            if want is None or have is None or int(have) == want:
                out.add(worker.get("sessionId"))
        for rec in records or ():
            updated = rec.get("updatedAt") or 0
            if rec.get("state") == "working" and 0 <= now - updated < BG_WORKING_FRESH:
                out.update((rec.get("sessionId"), rec.get("resumeSessionId"), rec.get("transcriptStem")))
    except (AttributeError, TypeError, ValueError):
        pass
    return frozenset(s for s in out if isinstance(s, str) and s)


def bg_live_sids(home, tree, now):
    """読み手: roster（procStart つき）と jobs の記録（bg_index）を読んで bg_live を返す。読めない物は空（bg_index と同じ）。"""
    claude = Path(home) / ".claude"
    workers = parse_roster(_read_json(claude / "daemon" / "roster.json"), starts=True)
    return bg_live(workers, bg_index(home, now).records, tree, now)


def agents_cli(home, now, timeout=5.0, *, bin_=None, env=None):
    """fixture → 無効化指定 → CLI（home ごとの10秒キャッシュ）の順で取得する。

    R144-M3-S1a: CLI は一覧の読み手（read_live と同じ _fetch）で起こす。返す辞書は parse_agents_json
    （終了コード 0 で JSON として読めた出力だけ・それ以外は {}）。キャッシュの寿命は呼び手の now で決める
    （10 秒の間は CLI を起こさない・失敗も {} で 10 秒持つ）。外れたら呼んだ時刻以降の新しい照会を取る。
    bin_・env は呼び手（scan_office）が渡す実体の道筋と最小の環境。bin_ が無ければ CLI を起こさず {}。
    R144-M3-S1b: parse_agents_json が実物の形を読むようになった＝実物の一覧で索引が空でなくなる（見える変化・
    止め方は呼び手の設定 agentsOverlay）。"""
    fixture = os.environ.get("OFFICE_AGENTS_FIXTURE")
    if fixture:
        return parse_agents_json(_read_json(Path(fixture)))
    if os.environ.get("OFFICE_AGENTS_CLI") == "0":
        return {}
    key = str(home)
    cached = _AGENTS_CACHE.get(key)
    if cached is not None and 0 <= now - cached["ts"] < 10:
        return copy.deepcopy(cached["value"])
    data = _fetch(bin_, env, timeout)["data"]
    value = parse_agents_json(data) if data is not None else {}
    _AGENTS_CACHE[key] = {"ts": now, "value": copy.deepcopy(value)}
    return value


def overlay(info, bg, agent, now):
    """承認・公式状態を優先してコピーを補完する。心拍と title は変更しない。

    R144-M3-S1b: 名前は bg（jobs の状態ファイル）の物だけを写す。agents の行の名前は写さない
    （employees の name は中継の許可リストにある＝写すと会話から作られた文が Cloudflare・スマホへ出る）。"""
    result = dict(info)
    bg = bg or {}
    agent = agent or {}
    if not info.get("ask"):
        if agent.get("waiting"):
            result["state"] = "waiting"
        elif bg.get("state") == "blocked":
            result["state"] = "waiting"
        elif bg.get("state") == "working" and bg.get("age", float("inf")) < 240:
            result["state"] = "working"
        elif bg.get("state") in ("done", "failed", "stopped"):
            if not (info.get("state") == "working" and info.get("age", float("inf")) < 25):
                result["state"] = "resting"
    if bg:
        result["bg"] = {key: copy.deepcopy(bg[key]) for key in _BG_FIELDS if key in bg}
    if not result.get("name"):
        name = bg.get("name")
        if name:
            result["name"] = name
    pid = agent.get("pid") or bg.get("roster", {}).get("pid")
    if pid:
        result["pid"] = pid
    return result
