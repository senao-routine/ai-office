#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""門 G1（R144-M3-S1a を本番に出して 24 時間・観測だけ）を、常駐が数えた統計から出す（正本= docs/session-identity.md の 10 節）。
S1b の配備の前後の比較（--snapshot）と、agents と transcript の食い違いの一覧（--mismatch）もここ（12 節）。

  python3 tools/identity_gate.py                       直近 24 時間の門（終了コードで答える）
  python3 tools/identity_gate.py --json                同じ判定と数を JSON で
  python3 tools/identity_gate.py --result <道筋>       {id:"U1", go, why, at} を書く（リポジトリの中は断る）
  python3 tools/identity_gate.py --snapshot [--json]   配備の前後の比較（件数だけ）
  python3 tools/identity_gate.py --mismatch [--json]   agents の status と transcript 由来の state が逆の行だけ（門 G2 の f）

門 G1 が読むのは $HOME/.claude/office_identity_stats.json（OFFICE_HOME があればその下・--stats で差し替え）だけ。数と閉じた鍵しか無い
＝名前・パス・セッション id は出ない。CLI も ps も起こさない。

  (a) 照会 500 回以上・成功率 99% 以上・p95 が 2.5 秒以内
  (b) interactive の行の pid・sid・startedAt が 100%・鍵の新種 0・知らない種類の行 0
  (c) interactive の行の数と expected_rows の差が ±1 の観測が 95% 以上
  (d) 登録簿との食い違い（続いた物）0

終了コード: 0＝進む（S1b・S1c・S2b-1 へ）／1＝止まる（S1b 以降を止め、S1a だけで運用する）／
2＝データ不足（照会 500 回・木との観測 30 回・記録の幅 23 時間・記録のある時間 12 のどれかに足りない）。

--snapshot（S1b・配備の前に記録し、配備の後 1・24・48 時間に同じ数え方で比べる）: 動いている常駐の GET /api/office（画面と同じ口・
X-Office-Local・--port）を 1 回読むか、--office <保存した office_json> を読み、件数だけを出す: state ごとの人数（全員と Claude）・
あなたの番・裏（bg）・部屋の席の区分（ui/core/world.js の zoneOf と同じ）・散歩してよい人（ui/core/life.js の canStroll と同じ）・
sources.claude.agentsCli・timeline（$HOME/.claude/office_timeline.sqlite を読むだけ）の state=waiting の区間の合計秒（直近 1 時間・24 時間）。
名前・パス・会話の id は出さない。終了コード: 0＝全部数えた／2＝読めない所か、形の崩れた所（必須の配列 employees・roster と
sources.claude の bg・agentsCli が無い・型が違う・要素が辞書でない）があった（読めた分は出す・途中で切れた応答も読めない）。
★/api/office は画面と同じ口＝まだ画面が受け取っていない許可の掲示があると、画面の計器（office_funnel の ask_seen）に 1 行が足される。

--mismatch（S1b・門 G2 の f）: claude agents --json を 1 回（常駐と同じ実体と最小の環境）と、表示の窓の中の transcript（読むだけ・
transcript だけから推定した state＝掲示〔ask〕の上書きの前・parse_session の estimate）を照らし、「動いている／止まっている」が逆の
行だけを出す（agents の busy と transcript の working が「動いている」・agents の idle／waiting と transcript の waiting／resting が
「止まっている」・ほかの語は照らさない）。出すのは番号・印（uuid の形の会話の id は先頭 8 字・それ以外は row-<一覧の中の番号>）・
agents の status・transcript の state だけ（計画 3.1.5 の決め・名前とパスは出さない）。
ターンの後に裏で Bash の道具のシェルが動いている会話（一覧は busy・transcript は waiting／resting・ps の木で会話の pid の直の子に
shell-snapshots を読むシェルがある）は逆に数えず、別の数（aside）にする＝どちらも正しい（11/24 に本番で確かめた・12 節）。
ps は 1 回だけ読む（読めなければ外さない＝多めに出す側）。
終了コード: 0＝逆の行が 2 本以下／1＝3 本以上／2＝測れない（一覧が読めない・照らせる行が 0）。
"""
import argparse
import datetime
import http.client
import json
import math
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import office_identity as oi  # noqa: E402
import source_claude_bg as scb  # noqa: E402
import source_procs as sp  # noqa: E402

VERDICT = {0: "進む", 1: "止まる", 2: "データ不足"}
OFFICE_PORT = 4780
SNAP_STATES = ("working", "waiting", "resting")
SNAP_ZONES = ("desk", "meeting", "lounge", "queue", "external")
SNAP_WINDOWS = (("1h", 3600), ("24h", 86400))
STROLL_MIN_AGE = 60                      # ui/core/life.js の LIFE.minAge（散歩してよい人は 60 秒以上返事を待っている）
TIMELINE_DB = ".claude/office_timeline.sqlite"
MISMATCH_MAX = 2                         # 門 G2 の (f): 逆の行が 2 本以下
_AGENTS_MOVING = {"busy": True, "idle": False, "waiting": False}      # agents の status → 動いているか（ほかの語は照らさない）
_STATE_MOVING = {"working": True, "waiting": False, "resting": False}  # transcript 由来の state → 動いているか
SHELL_SNAPSHOT_MARK = "/shell-snapshots/"  # Claude Code の Bash の道具のシェルが最初に読むファイルの置き場（引数のこの字だけを見る）


def _home():
    return Path(os.environ.get("OFFICE_HOME") or Path.home())


def default_stats():
    return oi.stats_path(_home())


def evaluate(path, now, hours):
    summ = oi.summary(oi.load(path), now, hours)
    rc, items, short = oi.gate(summ, hours)
    return rc, summ, items, short


def _inside_repo(target):
    target = Path(target).expanduser().resolve()
    try:
        target.relative_to(ROOT.resolve())
        return True
    except ValueError:
        return False


def write_result(target, rc, items, short, now):
    """U1.result.json（{id, go, why, at}）を書く。リポジトリの中は断る（実機の数を公開物に混ぜない）。"""
    if _inside_repo(target):
        raise SystemExit("✗ 結果はリポジトリの外に置く（作業フォルダの U1.result.json）")
    go = {0: True, 1: False}.get(rc)
    why = "／".join(short) if rc == 2 else "／".join("(%s) %s" % (k, text) for k, ok, text in items if not ok) or "全部通った"
    at = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat(timespec="seconds")
    Path(target).expanduser().write_text(json.dumps({"id": "U1", "go": go, "why": why, "at": at},
                                                    ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ── S1b: 配備の前後の比較（--snapshot）──────────────────────────────────────────────────────────
# 席の区分と散歩は画面の純関数（ui/core/world.js の needsAttention・zoneOf、ui/core/life.js の canStroll）の写し。
# 同じ答えになることは tests/test_identity_snapshot.py が node で画面の関数と照らして固定する（写しがずれたら赤）。

def _truthy(value):
    """JS の真偽（空の {}・[] も真・0・NaN・""・null は偽）。整数は NaN にならない＝巨大な整数でも float に直さない。"""
    if value is None or value is False:
        return False
    if isinstance(value, int) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, float):
        return value != 0 and not math.isnan(value)
    if isinstance(value, str):
        return value != ""
    return True


def _num(value):
    """JS の Number(v) に寄せた数（bool は 1／0・数の字はその数・読めない字は NaN・ほかは 0）。
    float に入らない巨大な整数は JS と同じく ±無限大（JSON.parse は 1e400 を Infinity に読む）＝例外で数えるのを止めない。"""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int):
        try:
            return float(value)
        except OverflowError:
            return math.inf if value > 0 else -math.inf
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except ValueError:
            return math.nan
    return 0.0


def needs_attention(p):
    """ui/core/world.js の needsAttention と同じ（attention が真偽ならそれ・無ければ承認まちか質問）。"""
    attention = p.get("attention")
    if isinstance(attention, bool):
        return attention
    return _num(p.get("approvalMin")) > 0 or _truthy(p.get("question"))


def zone_of(p):
    """ui/core/world.js の zoneOf と同じ（external・queue・lounge・meeting・desk）。"""
    if _truthy(p.get("external")):
        return "external"
    if needs_attention(p):
        return "queue"
    if p.get("state") == "resting":
        return "lounge"
    if _num(p.get("minions")) > 0:
        return "meeting"
    return "desk"


def can_stroll(p):
    """ui/core/life.js の canStroll（buildWorld の後の人）と同じ: 机で返事を待っている・呼んでいない・60 秒以上・道具や考え中でない。"""
    state = p.get("state") if _truthy(p.get("state")) else "idle"
    kind = p.get("kind") if _truthy(p.get("kind")) else "idle"
    age = _num(p.get("age"))
    age = age if _truthy(age) else 0.0
    stuck = p.get("stuckTool") if _truthy(p.get("stuckTool")) else ""
    stuck_text = stuck if isinstance(stuck, str) else "x"
    return (zone_of(p) == "desk" and state == "waiting" and not needs_attention(p)
            and math.isfinite(age) and age >= STROLL_MIN_AGE
            and kind not in ("tool", "think") and not stuck_text.strip())


def _rows(office, key, problems):
    """office_json の配列（employees・roster）。配列でない・無いときと、辞書でない要素があるときは problems に閉じた名前を足す。"""
    raw = office.get(key)
    if not isinstance(raw, list):
        problems.append(key)
        return [], False
    rows = [r for r in raw if isinstance(r, dict)]
    if len(rows) != len(raw):
        problems.append(key + "[]")
    return rows, bool(raw)


def snapshot_counts(office):
    """office_json → 件数だけの辞書（純関数・名前・パス・id を持たない）。席の人は roster（無ければ employees）＝buildWorld と同じ。
    必須の配列（employees・roster）と値（sources.claude の bg・agentsCli）が無い・型が違うときは、読めた分を数えて problems に
    閉じた名前を並べる（正当な空の配列は 0 件＝problems に入れない）。"""
    office = office if isinstance(office, dict) else {}
    problems = []
    employees, _ = _rows(office, "employees", problems)
    roster, has_roster = _rows(office, "roster", problems)
    people = roster if has_roster else employees

    def states(rows):
        out = {s: 0 for s in SNAP_STATES}
        out["other"] = 0
        for e in rows:
            out[e.get("state") if e.get("state") in SNAP_STATES else "other"] += 1
        return out
    claude = [e for e in employees if e.get("vendor") == "claude"]
    zones = {z: 0 for z in SNAP_ZONES}
    for p in people:
        zones[zone_of(p)] += 1
    sources = office.get("sources")
    if not isinstance(sources, dict):
        problems.append("sources")
        sources = {}
    cl = sources.get("claude")
    cl_ok = isinstance(cl, dict)
    if not cl_ok:
        if "sources" not in problems:
            problems.append("sources.claude")
        cl = {}
    bg = cl.get("bg") if type(cl.get("bg")) is int and cl.get("bg") >= 0 else None
    agents_cli = cl.get("agentsCli") if isinstance(cl.get("agentsCli"), bool) else None
    if cl_ok and bg is None:
        problems.append("sources.claude.bg")
    if cl_ok and agents_cli is None:
        problems.append("sources.claude.agentsCli")
    return {
        "employees": len(employees), "claude": len(claude), "people": len(people),
        "states": states(employees), "statesClaude": states(claude),
        "attention": sum(1 for p in people if needs_attention(p)),
        "bg": bg,
        "zones": zones,
        "strolling": sum(1 for p in people if can_stroll(p)),
        "agentsCli": agents_cli,
        "problems": problems,
    }


def fetch_office(port, timeout=10.0):
    """動いている常駐の GET /api/office を 1 回（画面と同じ口・X-Office-Local・プロキシを通さない）。読めなければ None。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request("http://127.0.0.1:%d/api/office" % int(port), headers={"X-Office-Local": "1"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, RecursionError, http.client.HTTPException):   # 途中で切れた応答・深すぎる入れ子も「読めない」
        return None
    return data if isinstance(data, dict) else None


def read_office_file(path):
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):                              # 深すぎる入れ子も「読めない」
        return None
    return data if isinstance(data, dict) else None


def timeline_waiting(path, now, windows=SNAP_WINDOWS):
    """timeline（読むだけ）の state=waiting の区間を、直近の窓ごとに秒で合計する（全員と Claude）。読めなければ None。
    開いたままの区間は最後に state を書いた時刻（meta の states_at）まで・それが無ければ今まで。
    2 つの読みは 1 つの読み取りのトランザクションの中（間に常駐の書き込みが入っても、どの時点の台帳とも合わない合計を出さない）。
    在るかの確かめも同じ例外の扱いの中（親のフォルダを辿れないと Python 3.9 の is_file は PermissionError を出す）。"""
    path = Path(path)
    try:
        if not path.is_file():
            return None
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)
    except (sqlite3.Error, ValueError, OSError):
        return None
    try:
        db.execute("BEGIN")
        meta = db.execute("SELECT v FROM meta WHERE k='states_at'").fetchone()
        rows = db.execute("SELECT p.start, p.end, s.vendor FROM spans p LEFT JOIN sessions s ON s.sid = p.sid "
                          "WHERE p.kind = 'state' AND p.label = 'waiting' AND (p.end IS NULL OR p.end > ?) AND p.start < ?",
                          (now - max(sec for _, sec in windows), now)).fetchall()
        db.execute("COMMIT")
    except sqlite3.Error:
        return None
    finally:
        db.close()
    try:
        cap = float(meta[0]) if meta else now
    except (TypeError, ValueError, OverflowError):
        cap = now
    cap = min(cap, now) if math.isfinite(cap) and cap > 0 else now
    out = {}
    for label, sec in windows:
        low, total, claude = now - sec, 0.0, 0.0
        for start, end, vendor in rows:
            try:
                begin = float(start)
                finish = float(end) if end is not None else cap
            except (TypeError, ValueError, OverflowError):     # その区間だけ不正（ほかの区間は数え続ける）
                continue
            part = min(finish, now) - max(begin, low)
            if part > 0 and math.isfinite(part):
                total += part
                claude += part if (vendor or "claude") == "claude" else 0.0
        out[label] = {"all": int(round(total)), "claude": int(round(claude))}
    return out


def snapshot(office, timeline_path, now):
    """件数の辞書（office が None なら席の数は空）と終了コード（0＝全部数えた・2＝読めない所か形の崩れた所があった）。"""
    snap = snapshot_counts(office) if office is not None else None
    waiting = timeline_waiting(timeline_path, now)
    out = {"at": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat(timespec="seconds"),
           "office": snap, "waitingSec": waiting}
    ok = snap is not None and not snap["problems"] and waiting is not None
    return (0 if ok else 2), out


def print_snapshot(rc, snap, source):
    sep = "・"
    print("▶ 配備の前後の比較（件数だけ・%s・%s）" % (snap["at"], source))
    office = snap["office"]
    if office is None:
        print("  - office_json を読めない（常駐が動いていないか、ファイルが読めない）")
    else:
        def states(d):
            return sep.join("%s %d" % (k, d[k]) for k in (*SNAP_STATES, "other") if k in SNAP_STATES or d[k])
        print("  セッション %d（Claude %d）・席の人 %d" % (office["employees"], office["claude"], office["people"]))
        print("  state 全員: " + states(office["states"]))
        print("  state Claude: " + states(office["statesClaude"]))
        print("  あなたの番 %d・裏（bg）%s・agentsCli %s" % (
            office["attention"], "?" if office["bg"] is None else office["bg"],
            "?" if office["agentsCli"] is None else str(office["agentsCli"]).lower()))
        print("  席の区分: " + sep.join("%s %d" % (z, office["zones"][z]) for z in SNAP_ZONES))
        print("  散歩してよい人 %d" % office["strolling"])
        if office["problems"]:
            print("  - 形が崩れている所（読めた分だけ数えた）: " + sep.join(office["problems"]))
    waiting = snap["waitingSec"]
    if waiting is None:
        print("  - timeline を読めない（%s が無いか開けない）" % TIMELINE_DB)
    else:
        for label, _ in SNAP_WINDOWS:
            print("  timeline の waiting（直近 %s）: 全員 %d 秒・Claude %d 秒" % (
                label, waiting[label]["all"], waiting[label]["claude"]))
    print("%s %s（rc %d）" % ("✓" if rc == 0 else "-", "数えた" if rc == 0 else "読めない所があった", rc))


# ── S1b: agents と transcript の食い違い（--mismatch・門 G2 の f）──────────────────────────────────

def row_label(sid, n):
    """端末に出す行の印: uuid の形の会話の id だけ先頭 8 字・それ以外は入力に由来しない印 row-<一覧の中の番号>
    （形の破れた短い id を丸ごと出さない）。"""
    return sid[:8] if scb._UUID_RE.match(sid or "") else "row-%d" % n


def list_positions(rows, data):
    """parse_live の行ごとに、一覧（読み取り済みの JSON の配列）の中の元の位置（1 から）。純関数。合わなければ None。
    parse_live は行を一覧の順に残す（台帳の行・知らない種類・形の破れた要素は落とす）＝前の行の位置より後ろから、種類と pid と sid が
    parse_live と同じ読み方（_positive_int・_text）で合う最初の要素を当てる（真偽や小数の pid・知らない種類の同じ pid と sid には当てない）。"""
    items = data if isinstance(data, list) else []
    out, start = [], 0
    for row in rows:
        pos = next((i for i in range(start, len(items))
                    if isinstance(items[i], dict) and items[i].get("kind") == row.kind
                    and scb._positive_int(items[i].get("pid")) == row.pid
                    and scb._text(items[i].get("sessionId")) == row.sid), None)
        if pos is not None:
            start = pos + 1
        out.append(None if pos is None else pos + 1)
    return out


def background_shells(tree, pids):
    """pids（一覧の行の pid）のうち、直の子に Claude Code の Bash の道具のシェル（シェルの名前で、引数に SHELL_SNAPSHOT_MARK）
    を持つ物の集合。純関数。引数の中身は返さない（pid だけ）。木が辞書でなければ空。"""
    tree = tree if isinstance(tree, dict) else {}
    want = {p for p in (pids or ()) if type(p) is int and p > 0}
    return frozenset(proc.ppid for proc in tree.values()
                     if proc.ppid in want and proc.name in sp.SHELL_NAMES and SHELL_SNAPSHOT_MARK in proc.args)


def mismatches(rows, states, positions=None, background=frozenset()):
    """parse_live の行と sid → transcript 由来の state から、動いている／止まっているが逆の行を返す。純関数。
    positions は行ごとの一覧の中の元の位置（list_positions）＝row-<番号> の番号（無ければ行の中の番号）。
    background は裏で Bash の道具のシェルが動いている行の pid（background_shells）＝agents が busy で transcript が止まっている行だけ
    照らさずに aside へ数える（ターンは終わっていて、裏の実行が残っている＝どちらも正しい）。ほかの組み合わせは今までどおり照らす。
    → (照らした行の数, [(印〔row_label〕, agents の status, transcript の state)]・一覧の順, 外した行の数)。"""
    checked, out, aside = 0, [], 0
    for n, row in enumerate(rows, 1):
        state = states.get(row.sid)
        if row.status not in _AGENTS_MOVING or state not in _STATE_MOVING:
            continue
        moving, shown = _AGENTS_MOVING[row.status], _STATE_MOVING[state]
        if moving and not shown and row.pid in background:
            aside += 1
            continue
        checked += 1
        if moving != shown:
            pos = positions[n - 1] if positions is not None and n - 1 < len(positions) else None
            out.append((row_label(row.sid, n if pos is None else pos), row.status, state))
    return checked, out, aside


def transcript_states(office, sids, now):
    """表示の窓の中の transcript（読むだけ）から、transcript だけで推定した state を出す（sid → state）。
    掲示（ask）の上書きの前の値（parse_session の estimate）＝掲示の有無で照らす結果が変わらない。窓は scan_office と同じ。"""
    out = {}
    projects = office.PROJECTS
    try:
        dirs = [d for d in projects.iterdir() if d.is_dir()] if projects.is_dir() else []
    except OSError:
        dirs = []
    for proj in dirs:
        try:
            files = list(proj.glob("*.jsonl"))
        except OSError:
            continue
        for f in files:
            if f.stem not in sids or f.stem in out:
                continue
            estimate = {}
            try:
                if now - f.stat().st_mtime > office.SHOW_WINDOW:
                    continue
                info = office.parse_session(f, now, estimate=estimate)
            except Exception:                 # noqa: BLE001 - 1 本の記録の失敗で全体を止めない
                continue
            if info and not (info.get("age", 0) > office.SHOW_WINDOW and not info.get("ask")):
                out[f.stem] = estimate.get("state")
    return out


def read_rows(agents_file=None):
    """一覧の行（parse_live の rows）・読めたか・行ごとの一覧の中の元の位置。agents_file は試験用（読み取り済みの一覧を渡す）。"""
    if agents_file:
        try:
            data = json.loads(Path(agents_file).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return (), False, []
        live = scb.parse_live(data)
    else:
        import office_server as office
        entry = scb._fetch(**office._agents_reader())          # read_live の本体＝Live と読み取り済みの一覧
        live, data = entry["live"], entry["data"]
    rows = tuple(live.rows)
    return rows, live.why in ("", "bad_row"), list_positions(rows, data)


def read_ps(ps_file=None, live=True):
    """ps の木（read_tree を 1 回）。ps_file は試験用（PS_ARGV の出力の形のファイル）。live が偽で ps_file も無ければ読まない。
    読めなければ None（裏のシェルの行を外さない＝多めに出す側）。"""
    if ps_file:
        try:
            return sp.parse_ps(Path(ps_file).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None
    return sp.read_tree() if live else None


def mismatch_report(now, agents_file=None, ps_file=None):
    """→ (終了コード, 照らした行の数, 逆の行, 裏のシェルで外した行の数, ps が読めたか)。"""
    rows, ok, positions = read_rows(agents_file)
    if not ok:
        return 2, 0, [], 0, False
    import office_server as office
    states = transcript_states(office, {r.sid for r in rows}, now)
    tree = read_ps(ps_file, live=agents_file is None)
    checked, bad, aside = mismatches(rows, states, positions, background_shells(tree, {r.pid for r in rows}))
    if not checked:
        return 2, 0, [], aside, tree is not None
    return (0 if len(bad) <= MISMATCH_MAX else 1), checked, bad, aside, tree is not None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--snapshot", action="store_true", help="配備の前後の比較（件数だけ・S1b）")
    mode.add_argument("--mismatch", action="store_true", help="agents の status と transcript の state が逆の行（門 G2 の f）")
    parser.add_argument("--stats", help="統計のファイル（既定は $HOME/.claude/office_identity_stats.json）")
    parser.add_argument("--hours", type=int, default=oi.WINDOW_H, help="見る時間（既定 24）")
    parser.add_argument("--json", action="store_true", help="判定と数を JSON で出す")
    parser.add_argument("--result", metavar="PATH", help="{id:U1, go, why, at} を書く（リポジトリの外だけ）")
    parser.add_argument("--office", metavar="PATH", help="--snapshot: 常駐の代わりに読む office_json のファイル")
    parser.add_argument("--port", type=int, default=OFFICE_PORT, help="--snapshot: 常駐のポート（既定 4780）")
    parser.add_argument("--now", type=float, help=argparse.SUPPRESS)        # 試験用（epoch 秒）
    parser.add_argument("--agents", help=argparse.SUPPRESS)                 # 試験用（--mismatch の一覧を CLI の代わりに）
    parser.add_argument("--ps", help=argparse.SUPPRESS)                     # 試験用（--mismatch の ps の木を ps の代わりに）
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    if args.snapshot:
        office = read_office_file(args.office) if args.office else fetch_office(args.port)
        rc, snap = snapshot(office, _home() / TIMELINE_DB, now)
        if args.json:
            print(json.dumps(dict(snap, rc=rc), ensure_ascii=False, indent=1))
        else:
            print_snapshot(rc, snap, "office_json のファイル" if args.office else "常駐の /api/office")
        return rc
    if args.mismatch:
        rc, checked, bad, aside, ps_ok = mismatch_report(now, args.agents, args.ps)
        if args.json:
            print(json.dumps({"rc": rc, "checked": checked, "max": MISMATCH_MAX, "aside": aside, "ps": ps_ok,
                              "rows": [{"n": i, "label": s, "agents": a, "transcript": t}
                                       for i, (s, a, t) in enumerate(bad, 1)]}, ensure_ascii=False, indent=1))
        else:
            print("▶ agents の status と transcript の state が逆の行（動いている／止まっている・照らした %d 行）" % checked)
            for i, (label, status, state) in enumerate(bad, 1):
                print("  %d  %s  agents %s  transcript %s" % (i, label, status, state))
            if aside:
                print("  （ターンの後に裏で Bash のシェルが動いている busy の %d 行は数えない）" % aside)
            if not ps_ok and args.agents is None:
                print("  ⚠ ps の木が読めない＝裏のシェルの行も逆に数えた")
            if rc == 2:
                print("- 測れない（一覧が読めないか、照らせる行が 0）（rc 2）")
            else:
                print("%s 逆 %d 行（門 G2 の f は %d 本以下）（rc %d）" % ("✓" if rc == 0 else "✗", len(bad), MISMATCH_MAX, rc))
        return rc
    path = Path(args.stats).expanduser() if args.stats else default_stats()
    rc, summ, items, short = evaluate(path, now, args.hours)
    if args.json:
        print(json.dumps({"rc": rc, "verdict": VERDICT[rc], "short": short,
                          "items": [{"key": k, "ok": ok, "text": text} for k, ok, text in items],
                          "summary": summ}, ensure_ascii=False, indent=1))
    else:
        print("▶ 門 G1（直近 %d 時間・記録 %d 行・幅 %.1f 時間）" % (args.hours, summ["hours"], summ["spanH"]))
        for key, ok, text in items:
            print("  %s (%s) %s" % ("✓" if ok else "✗", key, text))
        if short:
            print("  - データ不足: " + "／".join(short))
        print("%s %s（rc %d）" % ("✓" if rc == 0 else ("✗" if rc == 1 else "-"), VERDICT[rc], rc))
    if args.result:
        write_result(args.result, rc, items, short, now)
    return rc


if __name__ == "__main__":
    sys.exit(main())
