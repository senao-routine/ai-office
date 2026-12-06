# -*- coding: utf-8 -*-
"""起動の旗の正本（R144-M3-S2a・正本= ~/.claude/plans/r142-r144-shared.md 4 節 #11・#16）。stdlib だけ・office_server を import しない。

  table_errors(rows) -> [文]                      表の必須の欄と行の整合の基準（1 本）。実行時の parse_table と開発時の
                                                  tools/check_tools_table.py の内側の検査が同じこの関数を使う（空＝合格）
  check(kind, model, effort) -> (model, effort)   表（ui/core/tools.json＝画面と同じ JSON）に在る値だけ。""＝指定なし・None＝その欄が不正
  check_flags(kind, flags) -> (flags, why)        旗の許可リスト（1 つ）。flags は検めて揃えた argv の並び（tuple）・why は "" か理由コード
  permission_modes(kind) -> tuple                 --permission-mode の閉じた正の一覧（表の道具の行の欄 permissionModes）
  name_ok(value) -> bool                          名前の値の文字種（選び口の名前・-n・--remote-control の名前）

旗の許可リストは、R142 の設定「起動の既定の引数」・出口 B が本人の窓から写す旗・型 A の台帳に残る旗・選び口の「スマホから触る」と名前が
共有する 1 本: `--remote-control [名前]`・`-n`／`--name <名前>`・`--permission-mode <一覧の値>` だけ。
権限の確認を飛ばす旗（`--dangerously-skip-permissions`・`--allow-dangerously-skip-permissions`・`--permission-mode bypassPermissions`）は
`skip_permissions` で断る。道筋を値に取る旗（`--add-dir` など）・位置引数・知らない旗・同じ旗の 2 回目は `bad_flag`。
表が読めない・形が壊れている間（Claude の行に --permission-mode の一覧が無いときも）は、指定なし（""・空の並び）しか通さない
（安全側＝スマホから触る・名前も通さない）。表の知らない欄（roles・minCli など）は読み飛ばす。
"""
import json
import threading
from pathlib import Path

CATALOG = Path(__file__).resolve().parent.parent / "ui" / "core" / "tools.json"
MODEL_TOOLS = ("claude", "codex")        # モデルの行を持つ道具（ほかの道具は models が空）
WIDE = "[1m]"                            # 1M の行の末尾（元の行が同じ道具に在ること）
NAME_MAX = 120
# 名前に使える記号（字と数字のほか）。制御文字・書式の文字（双方向の上書きなど）・絵文字は str.isalnum が偽＝通らない
_NAME_PUNCT = frozenset(" 　_-./:()・")
_SKIP_FLAGS = frozenset({"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"})
_SKIP_MODES = frozenset({"bypassPermissions"})
_LOCK = threading.Lock()
_CACHE = {"key": None, "table": {}}


def _words(values):
    """表の語の並び → tuple。並びでない・語でない・空・「-」で始まる・重なる値があれば None（表が壊れている）。"""
    if not isinstance(values, list):
        return None
    out = []
    for value in values:
        if not isinstance(value, str) or not value or value.startswith("-") or value in out:
            return None
        out.append(value)
    return tuple(out)


def _ident(value):
    return isinstance(value, str) and value != "" and not value.startswith("-")


def table_errors(rows):
    """表の必須の欄と行の整合（基準の 1 本・空＝合格）→ 食い違いの文の並び。実行時（parse_table）と開発時（check_tools_table）が
    同じこの関数を使う。根は配列（道具ごとの行）・道具とモデルの id は表の全体で一意・「-」で始まる値なし・effort の列は重ならない
    （モデルの列は空でもない）・各モデルの effort ⊆ 道具の effort・Claude と Codex 以外の道具は models が空・1M の行（末尾 [1m]）は
    元の行が同じ道具に在る・--permission-mode の閉じた正の一覧（欄 permissionModes）は Claude の行だけに在り、空でなく、権限の確認を
    飛ばす値を持たない・Claude と Codex の行が在る。知らない欄（roles・minCli など）は見ない。"""
    if not isinstance(rows, list):
        return ["根が配列（道具ごとの行）でない"]
    errs, tool_ids, model_ids = [], set(), set()
    for n, row in enumerate(rows):
        if not isinstance(row, dict):
            errs.append(f"{n} 行目が辞書でない")
            continue
        tid = row.get("id")
        if not _ident(tid):
            errs.append(f"{n} 行目の id が不正")
            continue
        if tid in tool_ids or tid in model_ids:
            errs.append(f"{tid}: id が重なる")
        tool_ids.add(tid)
        efforts, models = row.get("efforts"), row.get("models")
        if _words(efforts) is None:
            errs.append(f"{tid}: effort の列が不正（並び・重なり・「-」で始まる値）")
            efforts = []
        if not isinstance(models, list):
            errs.append(f"{tid}: models が並びでない")
            continue
        if tid not in MODEL_TOOLS and models:
            errs.append(f"{tid}: Claude と Codex 以外の道具は models が空")
        ids = [m.get("id") for m in models if isinstance(m, dict)]
        for model in models:
            mid = model.get("id") if isinstance(model, dict) else None
            if not _ident(mid):
                errs.append(f"{tid}: モデルの id が不正")
                continue
            if mid in model_ids or mid in tool_ids:
                errs.append(f"{tid}: モデルの id {mid} が重なる")
            model_ids.add(mid)
            own = _words(model.get("efforts"))
            if not own:
                errs.append(f"{tid}/{mid}: effort の列が空・重なり・不正")
            elif not set(own) <= set(efforts):
                errs.append(f"{tid}/{mid}: 道具の列に無い effort {sorted(set(own) - set(efforts))}")
            if mid.lower().endswith(WIDE) and mid[:-len(WIDE)] not in ids:
                errs.append(f"{tid}/{mid}: 1M の行の元の行が表に無い")
        modes = row.get("permissionModes")
        if tid == "claude":
            if not _words(modes):
                errs.append("claude: permissionModes（--permission-mode の閉じた正の一覧）が無い・不正")
            elif _SKIP_MODES & set(modes):
                errs.append("claude: permissionModes に権限の確認を飛ばす値がある")
        elif modes is not None:
            errs.append(f"{tid}: permissionModes は Claude の行だけ")
    for tid in MODEL_TOOLS:
        if tid not in tool_ids:
            errs.append(f"{tid} の行が無い")
    return errs


def parse_table(rows):
    """表 → {道具: {"efforts": tuple, "models": {id: tuple}, "modes": tuple}}。table_errors に 1 つでも当たれば {}
    （有効な表が無い＝指定なしの起動だけ）。"""
    if table_errors(rows):
        return {}
    return {row["id"]: {"efforts": tuple(row["efforts"]),
                        "models": {m["id"]: tuple(m["efforts"]) for m in row["models"]},
                        "modes": tuple(row.get("permissionModes") or ())} for row in rows}


def _table():
    """表を読む（更新の時刻・大きさ・inode が同じ間は前の結果を使う）。読めない・壊れている＝{}。"""
    path = Path(CATALOG)
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size, st.st_ino)
    with _LOCK:
        if _CACHE["key"] == key:
            return _CACHE["table"]
    try:
        table = parse_table(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        table = {}
    with _LOCK:
        _CACHE.update(key=key, table=table)
    return table


def check(kind, model, effort):
    """(表にある model, effort)。None と "" は指定なし（"" を返す）・表に無い値と型違いは None（その欄が不正）。
    effort は、モデルを選んだらそのモデルの列・指定しないなら道具の列の中だけ（どちらも道具の列の中に限る）。"""
    tool = _table().get(kind) if isinstance(kind, str) else None
    if model is None or model == "":
        m = ""
    elif tool is not None and isinstance(model, str) and model in tool["models"]:
        m = model
    else:
        m = None
    if effort is None or effort == "":
        e = ""
    elif tool is None or m is None or not isinstance(effort, str):
        e = None
    else:
        allowed = tool["models"][m] if m else tool["efforts"]
        e = effort if effort in allowed and effort in tool["efforts"] else None
    return m, e


def permission_modes(kind):
    """--permission-mode の閉じた正の一覧（表の道具の行の欄 permissionModes・無い道具は空）。"""
    tool = _table().get(kind) if isinstance(kind, str) else None
    return tool["modes"] if tool else ()


def name_ok(value):
    """名前の値の文字種: 字・数字・空白・`_ - . / : ( ) ・`・120 字まで・先頭が「-」でない・制御文字なし・空白だけでない。"""
    return (isinstance(value, str) and 0 < len(value) <= NAME_MAX and not value.startswith("-")
            and value.strip(" 　") != "" and all(ch.isalnum() or ch in _NAME_PUNCT for ch in value))


def check_flags(kind, flags):
    """旗の許可リスト（1 つ）→ (揃えた並び, "")／(None, 理由コード)。揃えた形: `--remote-control`（名前つきは `--remote-control=<名前>`）・
    `-n <名前>`・`--permission-mode <値>`。並びは受けた順のまま。Claude だけ（ほかの道具は空の並びだけ通す）。
    表を有効に読めていない間（表が読めない・壊れている・Claude の行の --permission-mode の一覧が空）は、空の並びしか通さない。"""
    if flags is None:
        flags = ()
    if not isinstance(flags, (list, tuple)) or not all(isinstance(f, str) for f in flags):
        return None, "bad_flag"
    if not flags:
        return (), ""
    if kind != "claude":
        return None, "bad_flag"
    modes = permission_modes(kind)
    if not modes:
        return None, "bad_flag"
    out, seen, i = [], set(), 0
    while i < len(flags):
        token = flags[i]
        name, eq, value = token.partition("=") if token.startswith("--") else (token, "", "")
        given = bool(eq)
        if name in _SKIP_FLAGS:
            return None, "skip_permissions"
        if name == "--remote-control":
            # 値は任意（CLI の解き方と同じ: 次の語が「-」で始まらなければ名前）
            if not given and i + 1 < len(flags) and not flags[i + 1].startswith("-"):
                value, given, i = flags[i + 1], True, i + 1
            if given and not name_ok(value):
                return None, "bad_flag"
            key, piece = name, ([f"--remote-control={value}"] if given else ["--remote-control"])
        elif name in ("-n", "--name"):
            if not given:
                if i + 1 >= len(flags):
                    return None, "bad_flag"
                value, i = flags[i + 1], i + 1
            if not name_ok(value):
                return None, "bad_flag"
            key, piece = "-n", ["-n", value]
        elif name == "--permission-mode":
            if not given:
                if i + 1 >= len(flags):
                    return None, "bad_flag"
                value, i = flags[i + 1], i + 1
            if value in _SKIP_MODES:
                return None, "skip_permissions"
            if value not in modes:
                return None, "bad_flag"
            key, piece = name, ["--permission-mode", value]
        else:
            return None, "bad_flag"
        if key in seen:
            return None, "bad_flag"
        seen.add(key)
        out.extend(piece)
        i += 1
    return tuple(out), ""
