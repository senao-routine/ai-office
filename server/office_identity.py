# -*- coding: utf-8 -*-
"""動いている会話の観測の数（R144-M3-S1a・正本= docs/session-identity.md の 10 節）。

常駐（office_server の main が serve する間）だけが数え、件数と閉じた記号だけを 1 時間ごとの行にして
$HOME/.claude/office_identity_stats.json（0600）へ足し込む（14 日より古い行は削る）。本文・パス・コマンド・セッション id・
名前は書かない。office_json と中継に載せない（識別の掟 I8）。診断（office_diag の識別の 1 行）と門 G1
（tools/identity_gate.py）は同じ summary() を読む。画面も判定も変えない（観測だけ）。

1 時間の行の鍵（どれも 0 以上の整数か、閉じた鍵の辞書）:
  q 本物の照会の回数／qok そのうち JSON の配列が返った回数（形の破れ bad_row を含む）／why 失敗の理由別／lat 所要の度数（LAT_EDGES_MS）
  ri interactive の行の数／rbad 形の契約を破った行の数／uk 知らない種類の行の数／ukq 知らない種類の行があった回（新種で free を止めた回）
  ukall sid の取れない知らない種類の行があった回（全会話の free を止めた回）／keys 鍵の新種の行があった回／dupq 同じ会話の行が 2 本あった回
  obs 木（ps）と比べた観測の回数／tfail ps が読めなかった回数／dok 行の数と expected_rows の差が ±1 以内の回／dd 差の度数（±2 で丸める）
  cand 候補（unlisted_candidates）に free を止められた回／cshape 止めた候補の引数の形／rego 登録簿を見られた回／regm 食い違いの種類別
  regp 続いた食い違い（5 秒以上あけた次の観測でも同じ pid が食い違う）／orph 親が launchd に替わった受信待機 hook の本数（その時間の最大）
"""
import json
import sys
from pathlib import Path

try:
    import office_common
    import source_claude_bg
    import source_procs
except ModuleNotFoundError:  # importlib でファイルを直接読む場合
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_common
        import source_claude_bg
        import source_procs
    finally:
        del sys.path[0]

STATS_NAME = "office_identity_stats.json"
SCHEMA = 1
HOUR = 3600
KEEP_SEC = 14 * 86400
OBS_EVERY = 60.0                          # 木の観測（ps 1 回）の間隔の下限＝照会 10 秒おきでも ps は 1 分に 1 回まで
FLUSH_EVERY = 600.0                       # ファイルへ足し込む間隔（行は 1 時間ごと・落ちたときに失う数を 10 分に抑える）
WINDOW_H = 24
STATS_MAX_BYTES = 4 * 1024 * 1024
WHY = ("no_cli", "timeout", "exit", "too_big", "not_json", "not_list", "bad_row")
LAT_EDGES_MS = (100, 250, 500, 1000, 1500, 2000, 2500, 3000, 5000)
LAT_OVER = 10 ** 6                        # p95 が最後の境を超えたときの値（ミリ秒の番兵）
DIFF_KEYS = ("-2", "-1", "0", "1", "2")
REG_KINDS = ("missing", "sid", "start")
SHAPES = source_procs.CANDIDATE_SHAPES
# 門 G1（M3-S1a を本番に出して 24 時間・計画書の S1a の節）。min_* はデータ不足の線（眠っている時間があっても 24 時間の半分は要る）
G1 = {"min_queries": 500, "ok_rate": 0.99, "p95_ms": 2500, "diff_rate": 0.95, "min_obs": 30, "min_hours": 12}

_SUM_KEYS = ("q", "qok", "ri", "rbad", "uk", "ukq", "ukall", "keys", "dupq",
             "obs", "tfail", "dok", "cand", "rego", "regp")
_MAX_KEYS = ("orph",)
_DICT_KEYS = (("why", WHY), ("dd", DIFF_KEYS), ("cshape", SHAPES), ("regm", REG_KINDS))


def _n(value):
    """0 以上の整数だけ（bool・小数・文字は 0）。"""
    return value if type(value) is int and value > 0 else 0


def hour_of(now):
    return int(float(now) // HOUR) * HOUR


def new_record(h):
    rec = {"h": int(h)}
    for key in _SUM_KEYS + _MAX_KEYS:
        rec[key] = 0
    for key, names in _DICT_KEYS:
        rec[key] = {name: 0 for name in names}
    rec["lat"] = [0] * (len(LAT_EDGES_MS) + 1)
    return rec


def record_for(pending, now):
    """pending（{h: 行}）の now の時間の行（無ければ作る）。"""
    h = hour_of(now)
    rec = pending.get(h)
    if rec is None:
        rec = pending[h] = new_record(h)
    return rec


def add_into(dst, src):
    """src の数を dst へ足す（知らない鍵・整数でない値は捨てる＝ファイルの中身を閉じた形に戻す）。"""
    if not isinstance(src, dict):
        return dst
    for key in _SUM_KEYS:
        dst[key] += _n(src.get(key))
    for key in _MAX_KEYS:
        dst[key] = max(dst[key], _n(src.get(key)))
    for key, names in _DICT_KEYS:
        part = src.get(key) if isinstance(src.get(key), dict) else {}
        for name in names:
            dst[key][name] += _n(part.get(name))
    lat = src.get("lat") if isinstance(src.get("lat"), list) else []
    for i in range(len(dst["lat"])):
        dst["lat"][i] += _n(lat[i]) if i < len(lat) else 0
    return dst


def lat_index(ms):
    for i, edge in enumerate(LAT_EDGES_MS):
        if ms <= edge:
            return i
    return len(LAT_EDGES_MS)


def fold_query(rec, live, sec, interactive=0, novelty=0):
    """本物の照会 1 回（read_live の観測の口が渡す Live と所要）を行へ足す。"""
    rec["q"] += 1
    why = getattr(live, "why", "") or ""
    if why in rec["why"]:
        rec["why"][why] += 1
    if why in ("", "bad_row"):
        rec["qok"] += 1
        rec["ri"] += _n(interactive)
        rec["rbad"] += _n(getattr(live, "bad", 0))
        unknown = _n(getattr(live, "unknown_kind", 0))
        rec["uk"] += unknown
        if unknown:
            rec["ukq"] += 1
        if source_claude_bg.unknown_kind_block(live)[0]:
            rec["ukall"] += 1
        if _n(novelty):
            rec["keys"] += 1
        if getattr(live, "dups", None):
            rec["dupq"] += 1
    try:
        ms = max(0.0, float(sec)) * 1000.0
    except (TypeError, ValueError):
        ms = 0.0
    rec["lat"][lat_index(ms)] += 1


def tree_facts(live, tree, registry, prev_mismatch, now):
    """照会の結果（Live）と同じころに読んだ木・登録簿 → 1 回の観測の数（純関数）。

    registry は source_procs.read_registry の結果（None＝登録簿の無い版）。prev_mismatch は前の観測で食い違った pid の集合。
    返す: {"diff", "cand"〔止めた候補の形の並び〕, "reg"〔{pid: 種類} か None〕, "persist", "orph"}。"""
    rows = tuple(getattr(live, "rows", ()) or ())
    inter = {r.pid for r in rows if r.kind == "interactive"}
    mismatch = source_procs.registry_mismatches(rows, tree, registry)
    return {
        "diff": len(inter) - len(source_procs.expected_rows(tree)),
        "cand": [source_procs.candidate_shape(tree[pid]) for pid in source_procs.unlisted_candidates(tree, rows, now)],
        "reg": None if registry is None else mismatch,
        "persist": len(set(mismatch) & set(prev_mismatch or ())),
        "orph": source_procs.orphan_inbox_waits(tree),
    }


def fold_tree(rec, facts):
    """1 回の観測（tree_facts の結果・None は ps が読めなかった回）を行へ足す。"""
    if facts is None:
        rec["tfail"] += 1
        return
    rec["obs"] += 1
    diff = int(facts.get("diff", 0))
    if abs(diff) <= 1:
        rec["dok"] += 1
    rec["dd"][str(max(-2, min(2, diff)))] += 1
    shapes = list(facts.get("cand") or ())
    if shapes:
        rec["cand"] += 1
    for shape in shapes:
        rec["cshape"][shape if shape in rec["cshape"] else "other"] += 1
    reg = facts.get("reg")
    if reg is not None:
        rec["rego"] += 1
        for kind in reg.values():
            if kind in rec["regm"]:
                rec["regm"][kind] += 1
        rec["regp"] += _n(facts.get("persist"))
    rec["orph"] = max(rec["orph"], _n(facts.get("orph")))


def stats_path(home):
    return Path(home) / ".claude" / STATS_NAME


def load(path):
    """統計のファイル → 時間順の行の並び（壊れた・大きすぎる・無いファイルは []。中身は閉じた形に戻す）。"""
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > STATS_MAX_BYTES:
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return []
    hours = raw.get("hours") if isinstance(raw, dict) else None
    out = {}
    for item in hours if isinstance(hours, list) else ():
        if isinstance(item, dict) and type(item.get("h")) is int and item["h"] >= 0 and item["h"] % HOUR == 0:
            add_into(out.setdefault(item["h"], new_record(item["h"])), item)
    return [out[h] for h in sorted(out)]


def save_add(path, pending, now):
    """pending（{h: 行}）をファイルの行へ足し込み、14 日より古い行を削って 0600 で置き換える（OSError は呼び手へ）。"""
    recs = {rec["h"]: rec for rec in load(path)}
    for h, rec in (pending or {}).items():
        add_into(recs.setdefault(h, new_record(h)), rec)
    keep = hour_of(now) - KEEP_SEC
    office_common.atomic_write_json(Path(path), {"v": SCHEMA, "hours": [recs[h] for h in sorted(recs) if h >= keep]},
                                    0o600)


def combine(records, pending):
    """ファイルの行とまだ書いていない行を合わせた時間順の並び。"""
    recs = {}
    for rec in list(records or ()) + list((pending or {}).values()):
        if isinstance(rec, dict) and type(rec.get("h")) is int:
            add_into(recs.setdefault(rec["h"], new_record(rec["h"])), rec)
    return [recs[h] for h in sorted(recs)]


def _p95(lat):
    total = sum(lat)
    if not total:
        return None
    need = -(-total * 95 // 100)          # 切り上げ
    seen = 0
    for i, count in enumerate(lat):
        seen += count
        if seen >= need:
            return LAT_EDGES_MS[i] if i < len(LAT_EDGES_MS) else LAT_OVER
    return LAT_OVER


def summary(records, now, hours=WINDOW_H):
    """直近 hours 時間の数をまとめる（診断と門 G1 が読む・数と閉じた鍵だけ）。"""
    start = float(now) - hours * HOUR
    tot = new_record(0)
    picked = [r for r in records or () if r["h"] + HOUR > start and r["h"] <= now]
    for rec in picked:
        add_into(tot, rec)
    first = min((r["h"] for r in picked), default=None)
    q, ri, obs = tot["q"], tot["ri"], tot["obs"]
    return {
        "windowH": hours, "hours": len(picked),
        "spanH": round(max(0.0, (float(now) - first) / HOUR), 2) if first is not None else 0.0,
        "q": q, "qok": tot["qok"], "okRate": (tot["qok"] / q) if q else None, "p95": _p95(tot["lat"]),
        "why": dict(tot["why"]), "ri": ri, "rbad": tot["rbad"],
        "rowsOkRate": ((ri - min(tot["rbad"], ri)) / ri) if ri else None,
        "keys": tot["keys"], "uk": tot["uk"], "ukq": tot["ukq"], "ukall": tot["ukall"], "dupq": tot["dupq"],
        "obs": obs, "tfail": tot["tfail"], "dok": tot["dok"], "diffRate": (tot["dok"] / obs) if obs else None,
        "dd": dict(tot["dd"]), "cand": tot["cand"], "cshape": dict(tot["cshape"]),
        "rego": tot["rego"], "regm": dict(tot["regm"]), "regp": tot["regp"], "orph": tot["orph"],
    }


def gate(summ, hours=WINDOW_H):
    """門 G1 → (rc, items, short)。rc 0＝進む・1＝止まる・2＝データ不足。

    items は (鍵, 通ったか, ja の文) の 4 つ（a 照会・b 形・c ps との差・d 登録簿）。short はデータ不足の理由（ja の文）。"""
    s = summ
    short = []
    if s["q"] < G1["min_queries"]:
        short.append("照会 %d 回（%d 回に足りない）" % (s["q"], G1["min_queries"]))
    if s["obs"] < G1["min_obs"]:
        short.append("木との観測 %d 回（%d 回に足りない）" % (s["obs"], G1["min_obs"]))
    if s["spanH"] < hours - 1:
        short.append("記録の幅 %.1f 時間（%d 時間に足りない）" % (s["spanH"], hours))
    if s["hours"] < min(G1["min_hours"], hours):
        short.append("記録のある時間 %d（%d に足りない）" % (s["hours"], min(G1["min_hours"], hours)))
    p95 = s["p95"]
    a = (s["okRate"] is not None and s["okRate"] >= G1["ok_rate"]
         and p95 is not None and p95 <= G1["p95_ms"])
    b = s["ri"] > 0 and s["rbad"] == 0 and s["keys"] == 0 and s["uk"] == 0
    c = s["diffRate"] is not None and s["diffRate"] >= G1["diff_rate"]
    d = s["regp"] == 0
    p95_text = "?" if p95 is None else ("5 秒超" if p95 >= LAT_OVER else "%s 秒以内" % _sec(p95))
    items = [
        ("a", a, "照会 %d 回・成功 %s（99%% 以上）・p95 %s（2.5 秒以内）" % (s["q"], _pct(s["okRate"]), p95_text)),
        ("b", b, "interactive の行の pid・sid・開始 %s・鍵の新種 %d 回・知らない種類 %d 行"
         % (_pct(s["rowsOkRate"]), s["keys"], s["uk"])),
        ("c", c, "行の数と expected_rows の差が ±1 以内 %s（95%% 以上・観測 %d 回）" % (_pct(s["diffRate"]), s["obs"])),
        ("d", d, "登録簿との食い違い（続いた物）%d" % s["regp"]),
    ]
    rc = 2 if short else (0 if all(ok for _, ok, _ in items) else 1)
    return rc, items, short


def _pct(value):
    return "?" if value is None else "%.1f%%" % (value * 100)


def _sec(ms):
    return ("%.2f" % (ms / 1000.0)).rstrip("0").rstrip(".")
