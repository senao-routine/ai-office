#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""モデルと effort の表（ui/core/tools.json）の検査（R144-M3-S2a・正本= ~/.claude/plans/r142-r144-shared.md 4 節 #16）。

  python3 tools/check_tools_table.py [--table PATH] [--home DIR]

内側（食い違いは赤＝終了 1）: server/office_tools.py の table_errors（実行時の読み parse_table と同じ基準の 1 本＝ここで赤の表は、
実行時も「有効な表が無い」＝指定なしの起動だけ）。根は配列（道具ごとの行）・道具とモデルの id は表の全体で一意・「-」で始まる値なし・
effort の列は重ならない・各モデルの effort ⊆ 道具の effort・Claude と Codex 以外の道具は models が空・1M の行（末尾 [1m]）は元の行が
表にある・--permission-mode の閉じた正の一覧（欄 permissionModes）は Claude の行だけに在り、権限の確認を飛ばす値を持たない。
知らない欄（R143 の roles・minCli など）では落ちない。表の並びは重い順（各道具の最後の行が最軽量）＝ui/core/tools.test.js が見る。
外側（材料が無い環境は ⚠ で読み飛ばす・食い違いは赤）:
  Codex の自己申告（<HOME>/.codex/models_cache.json の supported_reasoning_levels）に表の effort が無い＝赤・モデルが無い＝⚠
  Claude の --help（--help を読むだけ・モデルは呼ばない）: 「CLI を回せない」（無い・起こせない・0 以外で終わる）＝⚠ と、
  「help が表を裏づけない」（0 で終わったのに --effort か --permission-mode の列挙が無い・列挙に表の値が無い）＝赤を分ける。
  片方の列挙だけ取れたときは、取れた方を照合する（無い方は赤）。
  環境変数 MODELS_JSON（本人の models.json・道筋は公開リポに書かない）があれば ids と表の id の一致・retired の id が表に無いこと
公開クローン・CLI の無い環境は ⚠ だけで終了 0。
"""
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "ui" / "core" / "tools.json"
# 基準の正本（実行時の読みと同じ関数）。sys.path を汚さずに道筋から読む（office_tools は import しても何も起こさない）
_SPEC = importlib.util.spec_from_file_location("office_tools_for_check", ROOT / "server" / "office_tools.py")
office_tools = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(office_tools)
MODEL_TOOLS = office_tools.MODEL_TOOLS
WIDE = office_tools.WIDE


def inner(rows):
    """表の内側の約束 → 食い違いの文の並び（空＝合格）。基準は office_tools.table_errors の 1 本（実行時の parse_table と同じ）。"""
    return office_tools.table_errors(rows)


def _tool(rows, tid):
    return next((r for r in rows if isinstance(r, dict) and r.get("id") == tid), {})


def codex_cache(home):
    """<home>/.codex/models_cache.json → {slug: [effort…]}（読めなければ None）。名前と effort の列だけを持つ。"""
    try:
        data = json.loads((Path(home) / ".codex" / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    out = {}
    for model in (data.get("models") if isinstance(data, dict) and isinstance(data.get("models"), list) else []):
        if isinstance(model, dict) and isinstance(model.get("slug"), str):
            levels = model.get("supported_reasoning_levels")
            out[model["slug"]] = [x.get("effort") for x in levels if isinstance(x, dict) and isinstance(x.get("effort"), str)] \
                if isinstance(levels, list) else []
    return out


def outer_codex(rows, home):
    """→ (赤の並び, ⚠ の並び)。"""
    cache = codex_cache(home)
    if cache is None:
        return [], ["Codex の自己申告（.codex/models_cache.json）が無い＝突き合わせを読み飛ばした"]
    errs, warns = [], []
    for model in _tool(rows, "codex").get("models") or []:
        mid = model.get("id") if isinstance(model, dict) else None
        if not isinstance(mid, str):
            continue
        if mid not in cache:
            warns.append(f"codex/{mid}: 自己申告に無い")
            continue
        extra = [e for e in model.get("efforts") or [] if e not in cache[mid]]
        if extra:
            errs.append(f"codex/{mid}: 自己申告に無い effort {extra}")
    return errs, warns


def claude_help():
    """claude --help の --effort と --permission-mode の列挙 → (facts, 回せない理由)。「CLI を回せない」（無い・起こせない・
    0 以外で終わる）＝(None, 理由)。0 で終われば列挙が欠けていても facts を返す（欠けは outer_claude が赤にする）。
    子の環境は最小・モデルは呼ばない。"""
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        from probe_cli import help_facts
    finally:
        del sys.path[0]
    bin_ = os.environ.get("OFFICE_CLAUDE_BIN") or shutil.which("claude")
    if not bin_:
        return None, "claude が見つからない"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/"), "LANG": "C"}
    try:
        res = subprocess.run([bin_, "--help"], capture_output=True, timeout=15, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"claude --help を起こせない（{type(exc).__name__}）"
    if res.returncode != 0:
        return None, f"claude --help が終了 {res.returncode}"
    return help_facts(res.stdout.decode("utf-8", "replace")), ""


def outer_claude(rows, facts, why=""):
    """→ (赤の並び, ⚠ の並び)。facts が None＝CLI を回せない（⚠）。列挙は取れた方を照合し、無い方は赤（help が表を裏づけない）。"""
    if facts is None:
        return [], [f"CLI を回せない（{why or 'claude --help'}）＝effort と --permission-mode の突き合わせを読み飛ばした"]
    claude, errs = _tool(rows, "claude"), []
    efforts, modes = facts.get("efforts") or [], facts.get("permission_modes") or []
    if not efforts:
        errs.append("claude --help に --effort の列挙が無い（表の effort を裏づけない）")
    else:
        for value in claude.get("efforts") or []:
            if value not in efforts:
                errs.append(f"claude: --help の --effort に無い {value}")
        for model in claude.get("models") or []:
            extra = [e for e in (model.get("efforts") or []) if e not in efforts] if isinstance(model, dict) else []
            if extra:
                errs.append(f"claude/{model.get('id')}: --help の --effort に無い {extra}")
    if not modes:
        errs.append("claude --help に --permission-mode の列挙が無い（表の permissionModes を裏づけない）")
    else:
        for mode in claude.get("permissionModes") or []:
            if mode not in modes:
                errs.append(f"claude: --help の --permission-mode に無い {mode}")
    return errs, []


def outer_models_json(rows, path):
    if not path:
        return [], ["MODELS_JSON が無い＝本人の models.json との突き合わせを読み飛ばした"]
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ["MODELS_JSON を読めない"], []
    ids = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(ids, dict):
        return ["MODELS_JSON に ids が無い"], []
    errs = []
    table_all = set()
    for tid in MODEL_TOOLS:
        want = {v for v in (ids.get(tid) or {}).values() if isinstance(v, str)} if isinstance(ids.get(tid), dict) else set()
        have = {m["id"][:-len(WIDE)] if m["id"].lower().endswith(WIDE) else m["id"]
                for m in _tool(rows, tid).get("models") or [] if isinstance(m, dict) and isinstance(m.get("id"), str)}
        table_all |= {m.get("id") for m in _tool(rows, tid).get("models") or [] if isinstance(m, dict)}
        if want != have:
            errs.append(f"{tid}: models.json の ids と表の id が違う（表に無い {sorted(want - have)}・ids に無い {sorted(have - want)}）")
    retired = data.get("retired") if isinstance(data.get("retired"), dict) else {}
    old = sorted(i for i in retired if i in table_all)
    if old:
        errs.append(f"退役した id が表に残る {old}")
    return errs, []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--table", default=str(TABLE))
    ap.add_argument("--home", default=os.environ.get("HOME", ""))
    args = ap.parse_args(argv)
    try:
        rows = json.loads(Path(args.table).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"✗ 表を読めない: {type(exc).__name__}")
        return 1
    errs, warns = inner(rows), []
    if not errs:
        facts, why = claude_help()
        for e, w in (outer_codex(rows, args.home), outer_claude(rows, facts, why),
                     outer_models_json(rows, os.environ.get("MODELS_JSON", ""))):
            errs += e
            warns += w
    for w in warns:
        print(f"⚠ {w}")
    for e in errs:
        print(f"✗ {e}")
    if errs:
        print(f"✗ 表の検査: {len(errs)} 件の食い違い")
        return 1
    print("✓ 表の検査: 内側は約束どおり" + ("・外側は突き合わせた" if not warns else f"・外側は {len(warns)} 件を読み飛ばした"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
