#!/bin/bash
# AI Office 本番サーバー運用: start / stop / status / boss / log
# 注意: P4常駐(launchd)登録中は 4780 は daemon が唯一の所有者。start/stop は拒否する
#       （stop=kill は KeepAlive で即復活する偽成功・直後の start は daemon を EADDRINUSE ループに落とすため）。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$ROOT/logs/office.log"
PORT=4780
# P4: 常駐インストール済み（plist実在＋configシード済）なら dev も同じ data/ を読む＝分岐させない。
# 明示 export 済みの OFFICE_DATA が最優先（OFFICE_CONFIG/OFFICE_HOME と同じ注入慣例）。
if [ -f "$ROOT/macapp/aioffice.env.sh" ]; then
  source "$ROOT/macapp/aioffice.env.sh"
else
  echo "⚠ macapp/aioffice.env.sh が無い: OFFICE_DATA 切替をスキップ" >&2
fi
LABEL="${AIOFFICE_LABEL:-com.senao.aioffice}"
if [ -z "${OFFICE_DATA:-}" ] && [ -f "${AIOFFICE_PLIST:-}" ] \
   && [ -n "${AIOFFICE_DEST_DEFAULT:-}" ] && [ -f "$AIOFFICE_DEST_DEFAULT/data/office_config.json" ]; then
  export OFFICE_DATA="$AIOFFICE_DEST_DEFAULT/data"
  echo "data: $OFFICE_DATA (P4常駐と共有)"
fi
daemon_guard() {
  if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
    echo "⚠ 常駐(launchd)が登録中です。dev の起動/停止の前に外してください:"
    echo "   launchctl bootout gui/\$(id -u)/$LABEL"
    exit 1
  fi
}
case "${1:-status}" in
  start)
    daemon_guard
    if lsof -ti tcp:$PORT -sTCP:LISTEN >/dev/null 2>&1; then echo "既に起動中: http://localhost:$PORT"; exit 0; fi
    mkdir -p "$ROOT/logs"
    nohup python3 "$ROOT/server/office_server.py" --port $PORT >> "$LOG" 2>&1 &
    sleep 1
    lsof -ti tcp:$PORT -sTCP:LISTEN >/dev/null && echo "🏢 起動: http://localhost:$PORT (log: logs/office.log)" \
      || { echo "✗ 起動失敗 (tail: )"; tail -5 "$LOG"; exit 1; }
    ;;
  stop)
    daemon_guard
    # -sTCP:LISTEN: リスナーだけを殺す（UIを開いているブラウザ等の接続中クライアントを巻き込まない）
    lsof -ti tcp:$PORT -sTCP:LISTEN | xargs kill 2>/dev/null && echo "退勤しました" || echo "起動していません"
    ;;
  status)
    if lsof -ti tcp:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
      curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$PORT/api/office" | python3 -c \
        'import json,sys; d=json.load(sys.stdin); c=d["counts"]; print("🏢 稼働中: 出勤%d 作業中%d 待機%d" % (len(d["employees"]), c["working"], c["waiting"]))'
    else
      echo "停止中 (start で起動)"
    fi
    ;;
  boss)
    # R143-S2a: ボスの報告を端末で 1 画面（GET /api/boss/brief だけ・文と名前の一覧だけ＝返事の本文と提案は出さない）。
    # 組み立ては office_boss.cli_lines（画面と同じ数）。まだ作っている（warming）ときは 1 秒おきに 5 回まで待つ
    if ! lsof -ti tcp:$PORT -sTCP:LISTEN >/dev/null 2>&1; then echo "停止中 (start で起動)"; exit 1; fi
    for _ in 1 2 3 4 5; do
      curl -s --max-time 5 -H "X-Office-Local: 1" "http://127.0.0.1:$PORT/api/boss/brief" | python3 -I -c '
import json, sys
sys.path.insert(0, sys.argv[1])
import office_boss
try:
    value = json.load(sys.stdin)
except ValueError:
    print("ボスのまとめを読めませんでした"); sys.exit(1)
if not isinstance(value, dict) or value.get("ok") is not True:
    value = value if isinstance(value, dict) else {}
    why = str(value.get("why") or "")
    if why == "warming":
        sys.exit(3)
    print(("ボスは止めてあります（" if value.get("disabled") else "ボスのまとめがありません（") + why + "）")
    sys.exit(1)
print("\n".join(office_boss.cli_lines(value)))' "$ROOT/server"
      rc=$?
      [ "$rc" = "3" ] || exit "$rc"
      sleep 1
    done
    echo "ボスのまとめをまだ作っています（もう一度どうぞ）"; exit 1
    ;;
  log) tail -n "${2:-30}" "$LOG" ;;
  *) echo "usage: officectl.sh start|stop|status|boss|log [n]"; exit 1 ;;
esac
