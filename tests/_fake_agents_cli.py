# -*- coding: utf-8 -*-
"""R144-M3-S1c のスモーク用の偽の claude（本物の claude もモデルも呼ばない・OFFICE_CLAUDE_BIN で差す）。

  <bin> --version            → 版の 1 行
  <bin> agents --json        → 生きている偽の会話の行（形の契約＝interactive・pid・uuid の sessionId・整数の startedAt）の JSON の配列
  <bin> --session-id <uuid>  → 端末の中の会話: 自分の pid と sid の行を置き場へ書き、行を読み続ける。「/clear」を含む行が来たら
                               同じ pid のまま新しい uuid の sid に替える（実物の /clear と同じ形＝F3）。「/resume <sid>」の行が来たら
                               同じ pid のままその sid に替える（別の端末と同じ会話を開いた形）。HUP・TERM・INT・入力の終わりで行を消して終わる
行の置き場はこの道具を作った一時フォルダの中だけ（HOME・本物の ~/.claude には触らない）。
"""
import json
from pathlib import Path

FAKE_CLAUDE = """#!/bin/sh
# 偽の claude（R144-M3-S1c のスモーク・tests/_fake_agents_cli.py が作る）。本物の claude もモデルも呼ばない
STATE={state}
case "$1" in
  --version) echo "9.9.9 (smoke)"; exit 0 ;;
  agents)
    printf '['
    sep=''
    for f in "$STATE"/*.row; do
      [ -f "$f" ] || continue
      printf '%s' "$sep"
      cat "$f"
      sep=','
    done
    printf ']\\n'
    exit 0 ;;
esac
sid=''
if [ "$1" = "--session-id" ]; then sid="$2"; fi
put() {{
  printf '{{"kind":"interactive","pid":%s,"sessionId":"%s","startedAt":1764000000000,"status":"idle","cwd":"/fixture/1","name":"s-1"}}' "$$" "$1" > "$STATE/$$.tmp"
  mv -f "$STATE/$$.tmp" "$STATE/$$.row"
}}
bye() {{ rm -f "$STATE/$$.row" "$STATE/$$.tmp"; exit 0; }}
trap bye HUP TERM INT
put "$sid"
echo "SMOKE claude READY"
while IFS= read -r line; do
  case "$line" in
    */clear*) sid=$(/usr/bin/uuidgen | /usr/bin/tr 'A-Z' 'a-z'); put "$sid"; echo "SMOKE claude CLEARED" ;;
    */resume\\ *) sid=$(printf '%s' "${{line##*/resume }}" | /usr/bin/tr -d '\\r '); put "$sid"; echo "SMOKE claude RESUMED" ;;
  esac
done
bye
"""


def make_fake_claude(root):
    """root の下に偽の claude（bin/claude）と行の置き場（state/）を作る → 偽の claude の道筋（文字列）。"""
    root = Path(root)
    bin_dir, state = root / "bin", root / "state"
    bin_dir.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    exe = bin_dir / "claude"
    exe.write_text(FAKE_CLAUDE.format(state=json.dumps(str(state))), encoding="utf-8")
    exe.chmod(0o755)
    return str(exe)


def live_rows(root):
    """置き場に今ある偽の会話の行（スモークの確かめ用）。"""
    rows = []
    for path in sorted((Path(root) / "state").glob("*.row")):
        try:
            rows.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return rows


def roster_with(world, *sessions, template="sess-fixture-0007"):
    """固定の世界の写しに、会話 sessions を名簿と社員の行として足す（名前は「端末の会話 N」・待ち無し・休憩中＝作業中でも
    あなたの番でもない＝ボスの下書きが「動いた」と見ない形）。"""
    out = json.loads(json.dumps(world))
    src = next(p for p in out["roster"] if p["session"] == template)
    employee = next((e for e in out.get("employees", []) if e.get("session") == template), None)
    quiet = {"attention": False, "approvalMin": 0, "question": "", "state": "resting"}
    for n, sid in enumerate(sessions, 1):
        name = f"端末の会話 {n}"
        brief = json.loads(json.dumps(src["sessions"][0]))
        brief.update(session=sid, attention=False, state="resting")
        out["roster"].append({**json.loads(json.dumps(src)), **quiet, "session": sid, "name": name,
                              "projectId": f"s1c000000{n:03d}", "sessions": [brief]})
        if employee:
            out["employees"].append({**json.loads(json.dumps(employee)), **quiet, "session": sid, "name": name})
    return out
