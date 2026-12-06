#!/bin/bash
# 受信フックの配布: リポジトリ正本 → ~/.claude/hooks/（グローバルStop hookが参照する場所）
# 使い方:  bash hooks/install.sh              # 配布＋配線チェック（未配線ならスニペット表示）
#          bash hooks/install.sh --wire       # ~/.claude/settings.json へ Stop hook を自動配線
#          bash hooks/install.sh --statusline # statusLine を capture ラッパーへ配線（R61=
#                                             # Claude枠%の実測記録。既存コマンドは
#                                             # office_usage/passthrough.cmd へ退避し表示維持）
#（いずれもバックアップ作成・冪等・既存キー温存）
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/.claude/hooks"
# 置き換えは同じフォルダの一時ファイルに書いてから mv（2026-10-14）。cp の上書きは inode が同じまま中身が変わり、
# 配備をまたいで待っている bash（受信・承認の hook は最長 12 時間待つ）が、python から戻った後に
# 「古いオフセットから新しい中身」を読む＝新しい方が長いと途中の行を実行して、その件の答えや配達が崩れる。
# mv なら待っている側は古い中身を最後まで読み、次の起動から新しい中身になる。リンクはリンクのまま中身を書く（今までどおり）。
PUT_FAIL=0
put() {  # put <src> <dst> <mode>
  local tmp=""
  if [ -L "$2" ]; then
    cp "$1" "$2" && chmod "$3" "$2" && { echo "✓ 配布: $2"; return 0; }
  else
    tmp="$(mktemp "$2.tmp.XXXXXX")" \
      && cp "$1" "$tmp" && chmod "$3" "$tmp" && mv -f "$tmp" "$2" && { echo "✓ 配布: $2"; return 0; }
    [ -n "$tmp" ] && rm -f "$tmp"
  fi
  echo "✗ 配布できませんでした: $2" >&2; PUT_FAIL=1; return 1
}
for f in office-inbox-wait.sh office-approval-wait.sh office-statusline-capture.sh office-event.sh; do
  put "$HERE/$f" "$HOME/.claude/hooks/$f" 755
done
# R100-0: hook が読む Python の部品（実行ファイルではない＝ +x しない）。office-event.sh は同じ場所から読む。
for f in office_shell_lex.py; do
  put "$HERE/$f" "$HOME/.claude/hooks/$f" 644
done
# R100-1b: 承認フックが「スマホからの許可」を自分の入力で確かめる危険判定（正本は server/approval_policy.py）。
# 無ければ remote の許可は一切通らない（安全側）。
put "$HERE/../server/approval_policy.py" "$HOME/.claude/hooks/approval_policy.py" 644
# R102-2: 3 段の拒否リスト（approval_policy.py が同じフォルダから読む・無ければ remote も review も通さない）
put "$HERE/../server/approval_review.py" "$HOME/.claude/hooks/approval_review.py" 644

# 配線の検査と自動追記。jq 依存をやめ python3 stdlib で完結
#（クリーンMacに jq は無い＝検出が常に「未配線」になる偽警告の根絶）。
python3 - "$HOME/.claude/settings.json" "${1:-}" <<'PYEOF'
import json
import os
import shutil
import sys
import time
from pathlib import Path

p = Path(sys.argv[1])
mode = sys.argv[2]
try:
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
except json.JSONDecodeError:
    print(f"✗ {p} がJSONとして壊れています。手で直してから再実行してください")
    sys.exit(1)
if not isinstance(data, dict):
    print(f"✗ {p} のトップレベルがオブジェクトではありません")
    sys.exit(1)


_BACKED_UP = []   # この実行で取ったバックアップ（1 回だけ）


def save(d):
    """バックアップ→tmp+rename の原子書込（--wire/--statusline 共通）。
    バックアップは 1 回の実行で最初の 1 回だけ＝実行前の元の設定（2026-11-15: --wire は Stop・PermissionRequest・
    イベントで 3 回書く。秒の境目をまたぐと 2 つ目のバックアップが「途中まで配線した後」の写しになり、
    負荷の高い Mac で test_hook_wire が 2 != 1 で落ちた）。"""
    if p.exists() and not _BACKED_UP:
        backup = p.with_name(p.name + ".bak-" + time.strftime("%Y%m%d%H%M%S"))
        shutil.copy2(p, backup)
        _BACKED_UP.append(backup)
        print(f"  バックアップ: {backup}")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


# R86-D 不変条件: timeout > office-inbox-wait.sh の LOOPS × INTERVAL（8640×5=43200秒）。
# timeout に達した hook は Claude Code が**出力を破棄して kill** するので、待機ループが
# 先に尽きる形を保つ（さもないと「読んで消したが渡せない」窓で指示が消える）。
# Stop hook の timeout に上限は無い（公式docs・実測で100000も受理される）。
HOOK_TIMEOUT = 44400
HOOK = {"hooks": [{"type": "command",
                   "command": 'bash "$HOME/.claude/hooks/office-inbox-wait.sh"',
                   "timeout": HOOK_TIMEOUT,
                   "statusMessage": "AI Office inbox…",
                   "asyncRewake": True}]}
# R86-H: 承認・質問フック（PermissionRequest）。待機は既定12時間＝同じ不変条件。
# ★これが未配線でもターミナルは通常どおり動く（配線して初めて「オフィスから答えられる」）。
PR_HOOK = {"hooks": [{"type": "command",
                      "command": 'bash "$HOME/.claude/hooks/office-approval-wait.sh"',
                      "timeout": HOOK_TIMEOUT,
                      "statusMessage": "AI Office approval…"}]}
SL_CMD = 'bash "$HOME/.claude/hooks/office-statusline-capture.sh"'

if mode == "--statusline":
    # R61: statusLine を capture ラッパーへ。既存コマンドはファイル退避（ネスト引用でも安全）
    sl = data.get("statusLine")
    cur = sl.get("command", "") if isinstance(sl, dict) else ""
    if "office-statusline-capture" in cur:
        print("✓ statusLine は配線済み（office-statusline-capture）")
    else:
        usage_dir = p.parent / "office_usage"
        if cur.strip():
            usage_dir.mkdir(parents=True, exist_ok=True)
            pt = usage_dir / "passthrough.cmd"
            pt.write_text(cur, encoding="utf-8")
            try:
                os.chmod(pt, 0o600)
            except OSError:
                pass
            print(f"  既存の statusLine コマンドを退避: {pt}（表示はそのまま維持）")
        data["statusLine"] = {"type": "command", "command": SL_CMD}
        save(data)
        print("✓ statusLine を配線しました（次のセッションから枠%を記録・"
              "ゲージが実測表示になります）")
    sys.exit(0)

stops = data.setdefault("hooks", {}).setdefault("Stop", [])
wired = any("office-inbox-wait" in h.get("command", "")
            for grp in stops if isinstance(grp, dict)
            for h in grp.get("hooks", []) if isinstance(h, dict))
if wired:
    # R86-D: 配線済みでも **timeout が短いまま**なら直す（旧7300＝2時間で受信待機が切れ、
    # 2時間以上アイドルのセッションへ送った指示が届かない実バグの本体）。冪等な自己修復。
    fixed = 0
    for grp in stops:
        if not isinstance(grp, dict):
            continue
        for h in grp.get("hooks", []):
            if (isinstance(h, dict) and "office-inbox-wait" in h.get("command", "")
                    and int(h.get("timeout") or 0) < HOOK_TIMEOUT):
                h["timeout"] = HOOK_TIMEOUT
                fixed += 1
    if fixed:
        save(data)
        print(f"✓ Stop hook の timeout を {HOOK_TIMEOUT} 秒へ更新（受信待機12時間に合わせた）")
    else:
        print("✓ ~/.claude/settings.json の Stop hook 配線を確認")
elif mode == "--wire":
    stops.append(HOOK)
    save(data)
    print("✓ Stop hook を配線しました（新しいセッションから有効）")
else:
    print("⚠ 指示配達が未配線です。自動配線: bash hooks/install.sh --wire")
    print("  （手動なら ~/.claude/settings.json の hooks.Stop に次の要素を追加）:")
    print(json.dumps(HOOK, ensure_ascii=False, indent=2))
# R86-H PermissionRequest の配線（Stop と同じ「配線済みなら timeout 自己修復」）
prs = data.setdefault("hooks", {}).setdefault("PermissionRequest", [])
pr_wired = [h for grp in prs if isinstance(grp, dict)
            for h in grp.get("hooks", []) if isinstance(h, dict)
            and "office-approval-wait" in h.get("command", "")]
if pr_wired:
    fixed = [h for h in pr_wired if int(h.get("timeout") or 0) < HOOK_TIMEOUT]
    for h in fixed:
        h["timeout"] = HOOK_TIMEOUT
    if fixed:
        save(data)
        print(f"✓ PermissionRequest hook の timeout を {HOOK_TIMEOUT} 秒へ更新")
    else:
        print("✓ ~/.claude/settings.json の PermissionRequest hook 配線を確認")
elif mode == "--wire":
    prs.append(PR_HOOK)
    save(data)
    print("✓ PermissionRequest hook を配線しました"
          "（承認・質問をAIオフィスから答えられます。新しいセッションから有効）")
else:
    print("⚠ 承認・質問の受け答えが未配線です。自動配線: bash hooks/install.sh --wire")

# R90-D5: イベント記録 hook（hooks/office-event.sh・記録専用・"async": true＝ターンを止めない）。
# 17 イベントに同じ1行を配線する。Stop は inbox-wait と**別 group**（asyncRewake の判定に干渉しない）。
# 既存 group には触らない（他プロジェクトの hook と同居）。配線済みでも async が落ちていれば自己修復。
EVENTS = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
          "PermissionRequest", "PermissionDenied", "Stop", "StopFailure", "SubagentStart",
          "SubagentStop", "TaskCreated", "TaskCompleted", "Notification", "SessionEnd",
          "PreCompact", "PostCompact"]
EV_CMD = 'bash "$HOME/.claude/hooks/office-event.sh"'


def ev_hook():
    return {"hooks": [{"type": "command", "command": EV_CMD, "timeout": 10, "async": True}]}


hooks_root = data.setdefault("hooks", {})


def _is_ours(h):
    # 他プロジェクトの同名 hook（/other/office-event.sh 等）を巻き込まない＝配布先の完全一致だけを「自分」とみなす
    return isinstance(h, dict) and h.get("type", "command") == "command" and h.get("command") == EV_CMD


def _unrestricted(grp):
    # matcher 付き group（例 "Edit|Write"）は一部のツールしか記録しない＝イベント全体の配線とは数えない
    return not isinstance(grp, dict) or not str(grp.get("matcher") or "").strip() or grp.get("matcher") == "*"


missing, healed = [], 0
for ev in EVENTS:
    groups = hooks_root.get(ev)
    if not isinstance(groups, list):
        groups = hooks_root[ev] = []
    found = [h for grp in groups if isinstance(grp, dict) and _unrestricted(grp)
             for h in grp.get("hooks", []) if _is_ours(h)]
    if not found:
        missing.append(ev)
        continue
    for h in found:
        if h.get("async") is not True:
            h["async"] = True
            healed += 1
if not missing:
    if healed:
        save(data)
        print(f"✓ イベント記録 hook の async を修復しました（{healed} 件）")
    else:
        print(f"✓ ~/.claude/settings.json のイベント記録 hook 配線を確認（{len(EVENTS)} イベント）")
elif mode == "--wire":
    for ev in missing:
        hooks_root[ev].append(ev_hook())
    save(data)
    print(f"✓ イベント記録 hook を配線しました（{len(missing)} イベント・async＝ターンを止めない。"
          "新しいセッションから有効）")
else:
    print("ℹ 即時反映・留守中ダイジェストの材料（イベント記録）は未配線です: bash hooks/install.sh --wire")

if "office-statusline-capture" not in str((data.get("statusLine") or {}).get("command", "")):
    print("ℹ Claude枠%の実測ゲージ: bash hooks/install.sh --statusline で配線できます")
PYEOF
rc=$?
# 配れなかった部品が 1 つでもあれば失敗で終える（無言で失敗しない・配線の検査は先に済ませる）
[ "$PUT_FAIL" = 0 ] || rc=1
exit "$rc"
