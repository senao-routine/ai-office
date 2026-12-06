#!/bin/bash
# AI Office 検証ハーネス一括実行（コミット前に必ず green にする）
# 使い方: bash "AI Office/verify.sh"   （SKIP_UI=1 でUIスモーク省略）
# R93/R87 で踏んだ: node の色付き出力（`\x1b[34mℹ fail 0`）は `grep -qE "^ℹ fail 0$"` に一致せず
# 「core ユニット失敗」と嘘をつく（背景実行＝擬似端末で node が色を付ける）。ここで一律に消す。
export NO_COLOR=1 FORCE_COLOR=0
set -u
cd "$(dirname "$0")"
# 呼び出しシェルの注入envを除染（P4デバッグ中のシェルから実行しても検証対象がすり替わらない）
unset OFFICE_DATA OFFICE_CONFIG OFFICE_HOME OFFICE_PICK_DIR OFFICE_FAKE_LAUNCH OFFICE_FAKE_GEN 2>/dev/null || true
NG=0
UI_SKIPPED=0
ng(){ echo "  ✗ $1"; NG=$((NG+1)); }
ok(){ echo "  ✓ $1"; }
# R99 Phase 0-C: 節ごとの経過秒を測る。**基準線が無いまま「増分 ≤ +60s」を門にしていた**ので、
# まず測る。`sec` を各節の頭で呼ぶと、前の節の秒数が logs/verify-runs.jsonl に 1 行積まれる。
# 失敗しても検証を止めない（計測が本体を壊さない）。VERIFY_TIMING=0 で黙る。
VT_START=$(date +%s); VT_LAST=$VT_START; VT_NAME=""; VT_LOG="$(pwd)/logs/verify-runs.jsonl"
VT_RUN="$(date +%Y%m%dT%H%M%S)"
sec(){
  [ "${VERIFY_TIMING:-1}" = "1" ] || return 0
  local now; now=$(date +%s)
  if [ -n "$VT_NAME" ]; then
    mkdir -p "$(dirname "$VT_LOG")" 2>/dev/null || true
    printf '{"run":"%s","section":"%s","sec":%s}\n' "$VT_RUN" "$VT_NAME" "$((now-VT_LAST))" >> "$VT_LOG" 2>/dev/null || true
  fi
  VT_NAME="$1"; VT_LAST=$now
}
vt_end(){
  [ "${VERIFY_TIMING:-1}" = "1" ] || return 0
  sec ""
  local total=$(($(date +%s)-VT_START))
  printf '{"run":"%s","section":"__total__","sec":%s,"ng":%s,"ui_skipped":%s}\n' \
    "$VT_RUN" "$total" "${NG:-0}" "${UI_SKIPPED:-0}" >> "$VT_LOG" 2>/dev/null || true
  echo "  ⏱ 所要 $((total/60)) 分 $((total%60)) 秒（節ごとの内訳= logs/verify-runs.jsonl）"
}
# 中断・失敗時も一時サーバー/一時dirを必ず片付ける（孤児:4797が次回の嘘greenを生むのを防ぐ）
SPID="" DPID="" VHOME="" HDIR="" DTMP="" DHOME="" MHOME=""
trap '[ -n "$SPID" ] && kill $SPID 2>/dev/null; [ -n "$DPID" ] && kill $DPID 2>/dev/null;
      rm -rf "$VHOME" "$HDIR" "$DTMP" "$DHOME" "$MHOME" 2>/dev/null' EXIT

sec "1/8"
echo "▶ 1/8 構文チェック (py_compile)"
python3 -m py_compile server/*.py tools/*.py tests/*.py 2>&1 && ok "全ファイル構文OK" || ng "構文エラー"

sec "2/8"
echo "▶ 2/8 stdlib番人 (server/ は標準ライブラリのみ)"
python3 tools/check_stdlib.py server/*.py || ng "server/ に外部依存が混入"
# tools/office_send.py も stdlib のみ（office_server は同梱の許可モジュール）
python3 tools/check_stdlib.py --allow office_server tools/office_send.py || ng "office_send.py に外部依存が混入"

# R80: シェルスクリプトの「$VAR の直後に全角文字」は bash が全角まで変数名と解釈して
# unbound variable で落ちる（setup.sh 作成時に実際に踏んだ）。日本語UIのスクリプトでは
# 再発しやすいので機械で止める。
python3 - <<'SHVAR' || ng "シェル変数展開の罠（\$VAR の直後に全角文字）"
import re, sys
from pathlib import Path
pat = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)(?=[^\x00-\x7f])")
bad = []
for f in Path(".").glob("**/*.sh"):
    if "node_modules" in str(f) or "_archive" in str(f):
        continue
    for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        for m in pat.finditer(line):
            bad.append(f"{f}:{i}: ${m.group(1)} の直後が全角（${{{m.group(1)}}} と書く）")
if bad:
    print("\n".join("  " + b for b in bad[:10]))
    sys.exit(1)
print("  ✓ シェル変数展開の罠なし（$VAR+全角）")
SHVAR

sec "2c"
echo "▶ 2c 素の Mac の python3 で server/ が動く（配布先で死なない）"
# 2026-09-17 の実測: office_events.py の注釈 2 行（PEP 604 の `dict | None`）だけで
# office_server / mcp_office / relay_agent / office_timeline が 3.9.6 で import できず、
# **Homebrew の python3 を入れていない Mac では 1 秒も動かない**状態だった。
# 開発機は 3.14 なので気づけず、▶12 の「素の Mac の python3」検査は封書だけを見ていた。
python3 tools/check_py39.py || ng "3.9 で落ちる書き方が server/ に入っている"
if [ -x /usr/bin/python3 ]; then
  P39TMP="$(mktemp -d)"
  if OFFICE_HOME="$P39TMP" /usr/bin/python3 -c "
import sys; sys.path.insert(0, 'server')
import office_server, mcp_office, relay_agent, office_timeline, office_events, office_door, source_door_log" >/dev/null 2>&1; then
    ok "素の Mac の python3（$(/usr/bin/python3 -V 2>&1 | cut -d' ' -f2)）で server/ が import できる"
  else
    ng "素の Mac の python3 で server/ が import できない（配布先で起動しない）"
  fi
  P39PORT=$(/usr/bin/python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
  OFFICE_HOME="$P39TMP" /usr/bin/python3 server/office_server.py --port "$P39PORT" >"$P39TMP/srv.log" 2>&1 &
  P39PID=$!
  P39OK=0
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 0.4
    curl -sf -H "X-Office-Local: 1" "http://127.0.0.1:$P39PORT/api/office" 2>/dev/null | grep -q '"employees"' && { P39OK=1; break; }
  done
  kill "$P39PID" 2>/dev/null; wait "$P39PID" 2>/dev/null
  [ "$P39OK" = "1" ] && ok "素の Mac の python3 で起動して /api/office が返る" \
    || ng "素の Mac の python3 で起動できない → $(tail -1 "$P39TMP/srv.log" 2>/dev/null | cut -c1-120)"
  rm -rf "$P39TMP"
else
  echo "  ℹ /usr/bin/python3 が無い環境（配布先の検査は省略）"
fi

sec "2b"
echo "▶ 2b 新UI(R50) の層と core ユニット"
# 層lint: ui/core が DOM/通信/時刻/乱数に触っていないこと＝core を node だけでテストできる前提を守る番人
python3 tools/js_layer_lint.py || ng "R50 層lint 違反（core の逆流）"
# R90: 未定義の CSS 変数は CSS がエラーにせず黙って無視する＝カードの背景だけ透明、のような
# 「目で見るまで分からない壊れ方」になる（2026-09-08 にダイジェストのカードで実発生）。
python3 tools/css_var_lint.py || ng "R90 CSS変数lint 違反（未定義の var()）"
python3 tools/mjs_wire_lint.py || ng "R90 配線lint（tests/*.mjs・スモークが走っていない／golden の表 3 か所がずれている）"
if command -v node >/dev/null 2>&1; then
  node --test tests/body_language.test.mjs tests/motion.test.mjs tests/attention_view.test.mjs || ng "R137 コマ数・歩行経路・姿勢・所作・挙手の見え方"
  # R90: presentation 側（ui/iso・ui/hud・ui/platform）の node テスト。
  # ★ここに**全部**列挙する。R90 で6本作ったのに、sound だけ配線して残り5本（33件）が
  #   どのゲートからも呼ばれていなかった（2026-09-08 の監査で発覚）。
  #   `tests/*.test.mjs` を glob で拾わないのは、relay 側（wrangler 前提）の .mjs を
  #   巻き込まないため。足したらこの行に足す。
  node --test tests/sound.test.mjs tests/hire_onboarding.test.mjs tests/hud_growth_frozen.test.mjs \
    tests/iso_acts.mjs tests/iso_floor_ao.mjs tests/iso_growth.test.mjs tests/rigbot.test.mjs tests/stream.test.mjs \
    tests/dialog_seal_kat.mjs tests/iso_no_fake_glow.test.mjs tests/hud_ids.test.mjs tests/hud_board_replay.test.mjs tests/hud_send_ask.test.mjs tests/term_input.test.mjs \
    tests/pxroom_tiles.test.mjs tests/activity.test.mjs tests/activity_view.test.mjs tests/activity_feed.test.mjs tests/cockpit_fixture.test.mjs tests/cockpit_room.test.mjs tests/cockpit_cells.test.mjs \
    tests/pwa_bootpx_contract.test.mjs tests/press_hold.test.mjs \
    || ng "R90 presentation の node テスト（音・雇う・成長・所作・床AO・ティア・配信・封書KAT・fake glow 非復活・HUD の DOM 契約・端末の入力・cockpit の家具の表とドット・cockpit の固定ワールド・cockpit の席の帳簿・PWA の起動契約・押している間は描き直さない）"
  UIJS_NG=0
  for F in $(find ui -name '*.js' -not -path 'ui/vendor/*' 2>/dev/null); do
    node --check "$F" >/dev/null 2>&1 || { echo "    構文エラー: $F"; UIJS_NG=1; }
  done
  [ "$UIJS_NG" = "0" ] && ok "新UI JS 構文" || ng "新UI JS 構文エラー"
  # R99-A3: design/ の受入ゲート（委譲先が書いたドットの「作り方」の掟）。書いてあっても
  # どこからも呼ばれていなかった。node --check を中で使うので node の分岐の内側に置く。
  # 何をどのファイルで見るかの正本は `python3 design/check.py --list`。ここに掟を書き写さない
  # （写しは見ていない範囲まで守られているように読める＝第 1 波の検収で、design/ だけを見る番号が
  # 製品の ui/cockpit まで守っているように読めると指摘された）。
  # design/ は公開物に無い（tools/_publish_excludes.sh）。開発ツリー（tools/publish_snapshot.sh が在る＝公開物・配布物から除外している。CLAUDE.md は受け取った人が /init で作りうるので印にしない）では必須＝消えたら赤
  if [ -d design ]; then
    python3 design/check.py || ng "R99 design ゲート違反（直し方は上の各行）"
  elif [ -f tools/publish_snapshot.sh ]; then
    ng "R99 design/ が無い（開発ツリーでは design ゲートは必須）"
  else
    echo "  ⚠ design/ は公開物に含めない＝design ゲートは省略"
  fi
  if ls ui/core/*.test.js >/dev/null 2>&1; then
    UT=$(node --test ui/core/*.test.js 2>&1)
    if echo "$UT" | grep -qE '^ℹ fail 0$'; then
      ok "core ユニット ($(echo "$UT" | grep -oE '^ℹ pass [0-9]+' | grep -oE '[0-9]+')件)"
    else
      ng "core ユニット失敗"; echo "$UT" | tail -20
    fi
  fi
else
  echo "  - node なし → 新UIのJS検査を省略"
fi

sec "2f"
echo "▶ 2f 配布物（zip / tar.gz）の除外が効いている"
# R97-D: 公開リポと配布物で除外リストがずれると、片方だけから内部物が漏れる。
# 正本は tools/_publish_excludes.sh の 1 本で、両方がそれを食う（--check は HEAD を見るだけ＝速い）。
bash tools/pack_release.sh --check || ng "配布物の除外に取りこぼしがある（bash tools/pack_release.sh --check）"
# 2026-10-04: wrangler のキャッシュ（Cloudflare のアカウントのメールと ID）が demo/.wrangler として追跡され、公開リポと配布 zip に入っていた。
# どの階層の .wrangler も追跡しない（.gitignore）＝追跡されていたら赤
if git ls-files | grep -q -E '(^|/)\.wrangler/'; then
  ng "wrangler のキャッシュが git に追跡されている（git rm --cached <path>・.gitignore の .wrangler/）"
else
  ok "wrangler のキャッシュ（アカウントの情報）は追跡されていない"
fi

sec "2e"
echo "▶ 2e 版が 1 箇所から波及している（server/office_version.py が正本）"
python3 tools/check_version.py || ng "版の食い違い（tools/check_version.py）"

sec "2d"
echo "▶ 2d JS 側の KAT とパリティ（wrangler 不要・毎回走る）"
# R97-B: この 7 本は node だけで走るのに RUN_RELAY=1 の裏に居た＝**既定の verify では一度も走らなかった**。
# CLAUDE.md 不変条件 #10「署名 canonical と KAT は Python/JS 両側」を、Python 側（▶4）だけが守っている状態だった。
# JS↔Python 署名パリティ＋APP_HTML canonical 検査（node のみ・node_modules不要＝クローン直後でも走る）
if command -v node >/dev/null 2>&1; then
  node tests/js_sign_kat.mjs && ok "JS署名KAT一致 (canonical相互運用)" || ng "JS署名KAT不一致"
  # R100-1b: スマホから許可の内側の署名（apvCanonical・challenge）を Python と同じ固定値で
  node tests/approve_kat.mjs >/dev/null && ok "R100-1b スマホ許可 KAT 一致（app.js の apvCanonical・challenge）" \
    || ng "R100-1b スマホ許可 KAT 不一致（node tests/approve_kat.mjs で詳細）"
  # R65: PWAへ移植した gloss が正本 ui/core/world.js と同一出力（片方だけ直すと落ちる）
  node tests/gloss_parity.mjs >/dev/null 2>&1 && ok "R65 gloss parity (PWA↔core 同一出力)" || ng "R65 gloss parity 不一致 (node tests/gloss_parity.mjs で詳細)"
  # R80-A11: ❗の「最優先の1件」がMacとスマホで一致すること（順序の正本を2つ持たない）
  node tests/triage_parity.mjs >/dev/null 2>&1 && ok "R80 ❗順序パリティ (PWA↔core 同一の先頭)" || ng "R80 ❗順序パリティ不一致 (node tests/triage_parity.mjs で詳細)"
  # R86-G: 「届かない」の判定を Mac/スマホで同一に保つ（片方だけ直すと❗中に嘘をつく）
  node tests/ismute_parity.mjs >/dev/null 2>&1 && ok "R86-G isMute パリティ (PWA↔core 同一)" || ng "R86-G isMute パリティ不一致 (node tests/ismute_parity.mjs で詳細)"
  node tests/badge_parity.mjs >/dev/null 2>&1 && ok "R86-I 識別バッジ パリティ (PWA↔core 同一・常に一意)" || ng "R86-I バッジ パリティ不一致 (node tests/badge_parity.mjs で詳細)"
  # P7: Web Push暗号KAT（RFC8291 Appendix A公式ベクタ＋VAPID自己検証・wrangler不要）
  node tests/webpush_kat.mjs >/dev/null 2>&1 && ok "Web Push KAT (RFC8291ベクタ+VAPID)" || ng "Web Push KAT失敗 (node tests/webpush_kat.mjs で詳細)"
  # R5: Cloudflare依存を読み込まず、worker.js から純関数だけを抽出して購読フィルタを固定。
  node -e 'const fs=require("fs"),a=require("assert");const s=fs.readFileSync("relay/src/worker.js","utf8"),i=s.indexOf("function pushTargets("),j=s.indexOf("// R5_PUSH_TARGETS_END",i);if(i<0||j<0)throw Error("pushTargets not found");eval(s.slice(i,j));const row=(d)=>({v:JSON.stringify(d)});a.strictEqual(pushTargets([row({depts:[]})],"開発").length,1);a.strictEqual(pushTargets([row({depts:["開発"]})],"開発").length,1);a.strictEqual(pushTargets([row({depts:["営業"]})],"開発").length,0);a.strictEqual(pushTargets([row({endpoint:"https://legacy"})],"開発").length,1)' \
    && ok "R5 pushTargets 空/一致/不一致/レガシー" || ng "R5 pushTargets フィルタ判定失敗"
else
  echo "  - node 無し → JS署名KAT省略"
fi

node tests/relay_usage_lint.mjs && ok "中継の使用量: 書込経路がすべて計上される" || ng "中継の使用量に数えていない書込経路がある（node tests/relay_usage_lint.mjs）"

sec "3/8"
echo "▶ 3/8 office_config.json 検証"
# R80 Phase4: アセット検査（sprite実在/PNGマジック/寸法）は退役＝assets/ ごと撤去した。
# 3D UIは ui/iso/tex/*.webp（▶3bのmodules番人が守る）だけを読む。ここはconfigの構造のみ。
python3 - <<'EOF' || ng "config検証失敗"
import json, sys
from pathlib import Path
_cfg_p = Path("office_config.json")
cfg = json.loads(_cfg_p.read_text()) if _cfg_p.exists() else {}
projects = cfg.get("projects", {})
if not isinstance(projects, dict):
    print("  ✗ projects が dict ではありません"); sys.exit(1)
bad = [k for k, v in projects.items() if not isinstance(v, dict)]
if bad:
    print(f"  ✗ 不正なプロジェクト項目: {bad}"); sys.exit(1)
print(f"  ✓ config OK ({len(projects)}プロジェクト)")
EOF

sec "3b"
echo "▶ 3b PWA同梱物 (通常束・3D遅延束・シェルが ui/ と一致・git追跡・worker構文)"
# R79: スプライト同梱(sprites_data.js)は全廃＝アバターはモノグラム・シーンは3D ESM。
# 生成物 relay/src/modules_data.js は worker.js が static import する＝未生成/未追跡だと
# クリーンclone/CIで wrangler deploy が丸ごと失敗し既存relay全ルートが落ちる。
# R77: PWAの3Dシーン用ESM同梱物も同じ掟（未生成/未追跡ならクリーンcloneのdeployが死ぬ）
# R98-W2: フロア帯のドット絵（文字グリッド）の番人。まだセルが無い間は「検査するものが無い」で通る。
PXOUT="$(python3 tools/px_lint.py 2>&1)"
if [ $? = 0 ]; then
  echo "$PXOUT" | sed 's/^/  /'
else
  echo "$PXOUT" | sed 's/^/  /'; ng "R98 ドット絵 lint（16×24・色数・枠・42セル・PNG禁止）"
fi
# R99 Phase 3: 俯瞰の部屋（cockpit）のドットの門（px_lint 第 2 モード）。値は正本を node で評価して読む。
# 何を見るかの正本は tools/px_lint.py の docstring の①〜⑦（ここに掟を書き写さない）。所要 約 0.1 秒（実測 0.08〜0.09 秒）。
# 回帰（わざと欠けたコマ・ずれた寸法・余ったタイル・PNG で赤）は tests/test_px_lint_cockpit.py（unittest で回る）
# 正本を node で評価する門＝ほかの node の門（▶2b・▶2d）と同じく node が無ければ省略と出す（理由の分からない赤にしない）
if command -v node >/dev/null 2>&1; then
  PXCOUT="$(python3 tools/px_lint.py --cockpit 2>&1)"
  if [ $? = 0 ]; then
    echo "$PXCOUT" | sed 's/^/  /'
  else
    echo "$PXCOUT" | sed 's/^/  /'; ng "R99 cockpit ドット lint（寸法の三点一致・3 ベンダー×全コマ・歩行の差・タイルの外形・配置表・契約と会議室の開口・画像 0）"
  fi
else
  echo "  ⚠ node 無し → R99 cockpit ドット lint を省略（正本を node で評価する門）"
fi
if PWA_GEN_OUT=$(python3 tools/gen_pwa_modules.py --check 2>&1); then
  ok "modules_data.js / modules_3d.js / app_html.js が ui/ と一致"
else
  # 理由を捨てない（3D の混入・閉包の欠けは再生成しても直らない＝理由が要る）
  echo "$PWA_GEN_OUT" | grep '✗' | sed 's/^/    /'
  ng "PWA同梱物 ドリフト/未生成/中身の掟違反（上の行）→ 直してから python3 tools/gen_pwa_modules.py で再生成しコミット"
fi
git ls-files --error-unmatch relay/src/modules_data.js >/dev/null 2>&1 \
  && ok "modules_data.js git追跡済み" \
  || ng "modules_data.js が未追跡 → git add relay/src/modules_data.js"
git ls-files --error-unmatch relay/src/modules_3d.js >/dev/null 2>&1 \
  && ok "modules_3d.js git追跡済み" \
  || ng "modules_3d.js が未追跡 → git add relay/src/modules_3d.js（実装担当は git 操作をせず人間へ引継ぎ）"
# R99-P4-7: PWA のホーム画面のアイコン（コードで描く PNG）と地の色は tools/gen_pwa_icons.py が正本から作る
# （絵= ui/cockpit/cells.js の claude.idle0・地= PWA のヘッダーの色）。worker.js が static import する＝未追跡だと clone の deploy が落ちる
if python3 tools/gen_pwa_icons.py --check >/dev/null 2>&1; then
  ok "pwa_icons.js が正本と一致（ホーム画面のアイコン・地の色・app.html の meta と link）"
else
  ng "PWA アイコンのドリフト → python3 tools/gen_pwa_icons.py で再生成しコミット"
fi
git ls-files --error-unmatch relay/src/pwa_icons.js >/dev/null 2>&1 \
  && ok "pwa_icons.js git追跡済み" \
  || ng "pwa_icons.js が未追跡 → git add relay/src/pwa_icons.js"
git ls-files --error-unmatch relay/src/app_html.js >/dev/null 2>&1 \
  && ok "app_html.js git追跡済み" \
  || ng "app_html.js が未追跡 → git add relay/src/app_html.js"
# R79: 撤去の恒久ピン＝スプライト同梱が「復活していない」ことを機械で守る
# R93: 光は post.js の bloom（emissive な画面材質）だけ。旧 fake glow 板（neonRing/HOLO/glowP…）の
#   復活を止める。`stage` はレイアウトのゾーン id なので語では禁止しない（材質キーとしてだけ禁止）。
if grep -nE '^\s*(neon|neonC|holo|glowP|glowC|reflP|reflC|screenGlow)\s*:' ui/iso/scene3d.js ui/iso/kit.js ui/iso/office.js \
   || grep -nE 'neonRing\(|HOLO_PANELS' ui/iso/*.js \
   || [ "$(cat ui/iso/*.js | grep -c AdditiveBlending)" -gt 1 ]; then
  ng "R93 フェイク発光の復活（旧キー/neonRing/HOLO/Additive>1）"
else
  ok "R93 発光は post.js bloom のみ（フェイク発光板なし）"
fi
if [ -f relay/src/sprites_data.js ] || [ -f tools/gen_pwa_sprites.py ]; then
  ng "スプライト同梱が復活している（R79で全廃＝アバターはモノグラム）"
else
  ok "スプライト同梱なし (R79全廃・アバター=モノグラム)"
fi
if command -v node >/dev/null 2>&1; then
  node --check relay/src/worker.js >/dev/null 2>&1 && ok "worker.js 構文OK" || ng "worker.js 構文エラー"
  node tests/pwa_app_html_kat.mjs && ok "APP_HTML バイト同一 (SHA-256)" || ng "APP_HTML SHA-256 不一致"
  node tests/ui_etag.mjs >/dev/null 2>&1 && ok "/ui/ の ETag はファイル単位 (1本直しても他は304)" || ng "/ui/ の ETag が版全体に戻っている → node tests/ui_etag.mjs"
else
  echo "  - node無し → worker.js構文チェック省略"
fi
# R90-H: サイズゲート。PWA 同梱物とテクスチャは「増えても気づかない」種類の退行なので上限を機械で固定。
#   modules_data.js raw ≤ 900KB / gzip ≤ 200KB（R148: ドット絵の粒を 2 倍にした分＝コマとタイルの文字のグリッドが 4 倍の字数になり、
#   生が 689,688B → 約 816,000B。運ぶ量は gzip で決まる＝ gzip の門は変えない。生は描き込んでも増えない〔1 文字 1 ドット〕。旧= 800KB・R99-P4-6 で PWA の部屋を 3D からドット絵へ＝3D の一式を外した。
#   実測 raw 380,925B / gzip 102,719B〔2026-09-26〕。3D（約 1MB）が戻れば必ず赤。旧の上限は 3.5MB/1.2MB）。
#   R122: 3D は別束 modules_3d.js。実測およそ raw 2.9MB / gzip 1.24MB に余裕を持たせ 3.4MB / 1.5MB。
#   通常束の上限は据え置き＝ドット絵を選んだ端末へ 3D の転送を混ぜない。
#   ui/iso*/tex は合計 ≤ 600KB・1枚 ≤ 80KB（GPT-Image デカールを足すときの天井）。
#   ui/iso/gen/*.js（生成什器）は 1 点 ≤ 160KB・合計 ≤ 3.5MB（デスクトップはローカル配信＝転送は初回だけ）。
python3 - <<'EOF' || NG=$((NG+1))
import gzip, pathlib, sys
root = pathlib.Path(".")
bad = []
m = root / "relay/src/modules_data.js"
if m.is_file():
    raw = m.read_bytes()
    gz = len(gzip.compress(raw, 6))
    if len(raw) > 900_000: bad.append(f"modules_data.js raw {len(raw)//1024}KB > 900KB")
    if gz > 200_000: bad.append(f"modules_data.js gzip {gz//1024}KB > 200KB（3D が PWA に戻っていないか）")
    print(f"  ✓ modules_data.js サイズ raw {len(raw)//1024}KB / gzip {gz//1024}KB")
m3 = root / "relay/src/modules_3d.js"
if m3.is_file():
    raw3 = m3.read_bytes()
    gz3 = len(gzip.compress(raw3, 6))
    if len(raw3) > 3_400_000: bad.append(f"modules_3d.js raw {len(raw3)}B > 3400000B")
    if gz3 > 1_500_000: bad.append(f"modules_3d.js gzip {gz3}B > 1500000B")
    print(f"  ✓ modules_3d.js サイズ raw {len(raw3)}B / gzip {gz3}B（別束・初回3D表示で読込）")
else:
    bad.append("modules_3d.js が無い")
for d in sorted(root.glob("ui/iso*/tex")):
    files = [p for p in d.iterdir() if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    for p in files:
        if p.stat().st_size > 80_000: bad.append(f"{p} {p.stat().st_size//1024}KB > 80KB")
    if total > 600_000: bad.append(f"{d} 合計 {total//1024}KB > 600KB")
    print(f"  ✓ {d} {len(files)}枚 合計 {total//1024}KB")
gen = [p for p in root.glob("ui/iso/gen/*.js") if p.name != "index.js"]
gtotal = sum(p.stat().st_size for p in gen)
for p in gen:
    if p.stat().st_size > 160_000: bad.append(f"{p} {p.stat().st_size//1024}KB > 160KB（三角形を減らす）")
    if not p.read_text(encoding="utf-8").startswith("// generated by tools/glb_to_geom.py"):
        bad.append(f"{p} は tools/glb_to_geom.py の生成物ではない")
if gtotal > 3_500_000: bad.append(f"ui/iso/gen 合計 {gtotal//1024}KB > 3500KB")
print(f"  ✓ ui/iso/gen 生成什器 {len(gen)}点 合計 {gtotal//1024}KB")
for b in bad: print(f"  ✗ {b}")
sys.exit(1 if bad else 0)
EOF


# ▶3d scene_sync --check は R52 旧UI削除で退役。office_scene.json＋/api/layout＋
# test_scene_geometry.py も R80 Phase4 で撤去済み（3Dの間取り正本= ui/core/nav.js）

sec "4/8"
echo "▶ 4/8 ユニットテスト (状態推定ゴールデン他)"
# 1回だけ走らせて、出力と終了コードの両方を取る（従来は表示用と判定用で**2回**回しており、
# 32秒×2の無駄に加えて「1回目green・2回目だけ落ちる」フレークを自ら作っていた）。
_ut_log="$(mktemp -t aioffice_unittest)"
# R100-0: unittest は**一時 HOME** で回す。従来は実 ~/.claude に書いていた（discover が先に office_server を
# import すると office_actions のパスが実 HOME で固まり、test_office_actions の監査・結果が本物の
# office_actions_audit.jsonl（3.4MB）へ追記されていた・2026-09-29 に実測）。OFFICE_HOME だけでは
# tearDown で pop するテストの後に実 HOME へ戻る＝HOME ごと差し替える。
# 番人: 実 ~/.claude の「人間の操作でしか変わらない」ファイルの mtime・サイズが動いたら赤。
# 監査ログ（office_actions_audit.jsonl）は本番デーモンが会話閲覧・ターミナル画面のたびに書く＝番人に入れると
# スマホを触っただけで赤になる。監査はテスト側の番人（tests/test_office_actions.py の _ensure_tmp_home）で守る。
_ut_home="$(mktemp -d -t aioffice_ut_home)"
_ut_guard() {
  for _f in office_action_results.json office_devices.json office_recipes.json \
            office_license.json office_license_signing.json office_secrets office_relay.json office_templates.json \
            office_remote_approve.json office_approve_keys.json office_door/bots.json; do
    stat -f "%N %m %z" "$HOME/.claude/$_f" 2>/dev/null || echo "$_f -"
  done
}
_ut_before="$(_ut_guard)"
HOME="$_ut_home" OFFICE_HOME="$_ut_home" python3 -m unittest discover -s tests -q >"$_ut_log" 2>&1
_ut_rc=$?
_ut_after="$(_ut_guard)"
rm -rf "$_ut_home"
tail -2 "$_ut_log" | sed 's/^/  /'
if [ "$_ut_rc" != "0" ]; then
  grep -E "^(FAIL|ERROR):" "$_ut_log" | head -5 | sed 's/^/  /'
  ng "unittest失敗（詳細: ${_ut_log}）"
else
  rm -f "$_ut_log"
fi
if [ "$_ut_before" != "$_ut_after" ]; then
  diff <(echo "$_ut_before") <(echo "$_ut_after") | grep '^>' | sed 's/^/  /'
  ng "unittest が実 ~/.claude を書き換えた（テストが一時 HOME の外へ書いている。同時刻に Mac で遠隔実行・ペアリングをした場合は誤検知）"
else
  ok "unittest は実 ~/.claude を書き換えていない（一時 HOME）"
fi

# テストポート: 既定4797（台帳）。dev.sh の fixtureサーバー等が使用中なら空きポートへ退避する。
# 先客のまま固定ポートへ撃つと、テストenv注入なしの実サーバーに /api/project/pick が刺さり
# 本物の「フォルダを選択」ダイアログが連発する（実際に起きた）。退避すれば dev と verify は共存できる。
TPORT=4797
SQUATTER=$(lsof -ti tcp:$TPORT 2>/dev/null | head -1)
if [ -n "$SQUATTER" ]; then
  TPORT=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
  echo "  ℹ :4797 は使用中 (PID $SQUATTER: $(ps -o command= -p "$SQUATTER" | head -c 90)) → :$TPORT で検査"
fi
sec "5/8"
echo "▶ 5/8 起動スモーク (フィクスチャHOME・:$TPORT)"
VHOME=$(python3 tests/make_home.py)
LAUNCH_MARKER="$VHOME/claude_launch.marker"
mkdir -p "$VHOME/data"
# 2026-08-10 ライセンス廃止: 機能ゲートが無いので鍵無しで全機能が使える（誰でも即開始）。
OFFICE_HOME="$VHOME" OFFICE_CONFIG="$VHOME/office_config.json" OFFICE_PICK_DIR="$VHOME/pickme" \
  OFFICE_DATA="$VHOME/data" OFFICE_FAKE_LAUNCH="$LAUNCH_MARKER" OFFICE_FAKE_CODEX="$VHOME/codex_queue.marker" OFFICE_FAKE_HIRE="$VHOME/hire.marker" \
  OFFICE_FAKE_CONFIRM=ok OFFICE_FAKE_NOTIFY="$VHOME/notify.txt" \
  python3 server/office_server.py --port $TPORT >/dev/null 2>&1 &
SPID=$!
sleep 1.2
API=$(curl -s -H "X-Office-Local: 1" http://127.0.0.1:$TPORT/api/office)
python3 - "$API" <<'EOF' || ng "APIスキーマ検証失敗"
import json, sys
from collections import Counter
d = json.loads(sys.argv[1])
emps = d["employees"]
assert len(emps) == 4, f"社員数 {len(emps)} != 4"
assert Counter(e["vendor"] for e in emps) == {"claude": 2, "codex": 2}
assert d["sources"]["codex"]["connected"] is True
for e in emps:
    for k in ("session", "state", "verb", "disp", "pending"):
        assert k in e, f"キー欠落: {k}"
print(f"  ✓ /api/office スキーマOK (社員{len(emps)})")
EOF
H_LOCAL='-H X-Office-Local:1'
# R100-0: 権限を動かす POST（承認への回答・スマホの登録/失効・許可リスト・封書の ON）は Origin 必須
H_ORIGIN="Origin: http://127.0.0.1:$TPORT"
# R90-D9: ローカル読み出し API と seen の CSRF 境界。
CODE=$(curl -s --max-time 3 -o /dev/null -w "%{http_code}" $H_LOCAL "http://127.0.0.1:$TPORT/api/digest")
[ "$CODE" = "200" ] && ok "/api/digest (200)" || ng "/api/digest 失敗 (code=$CODE)"
CODE=$(curl -s --max-time 3 -o /dev/null -w "%{http_code}" $H_LOCAL "http://127.0.0.1:$TPORT/api/timeline")
[ "$CODE" = "200" ] && ok "/api/timeline (200)" || ng "/api/timeline 失敗 (code=$CODE)"
CODE=$(curl -s --max-time 3 -o /dev/null -w "%{http_code}" -X POST "http://127.0.0.1:$TPORT/api/seen")
[ "$CODE" = "403" ] && ok "/api/seen CSRFガード (ヘッダ無403)" || ng "/api/seen CSRF失敗 (code=$CODE)"
# SSE は close まで続くため curl の2秒タイムアウトは正常。先頭に hello が届くこと。
SSE=$(curl -sN --max-time 2 -H X-Office-Local:1 "http://127.0.0.1:$TPORT/api/events" | head -c 200)
case "$SSE" in
  *"event: hello"*) ok "/api/events SSE hello" ;;
  *) ng "/api/events SSE hello が届かない" ;;
esac
CODE=$(curl -s --max-time 2 -o /dev/null -w "%{http_code}" "http://127.0.0.1:$TPORT/api/events")
[ "$CODE" = "403" ] && ok "/api/events CSRFガード (ヘッダ無403)" || ng "/api/events CSRF失敗 (code=$CODE)"
curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/office \
  | python3 -c 'import sys,json; e=json.load(sys.stdin)["events"]; assert type(e["seq"]) is int and e["seq"] >= 3; assert type(e["wired"]) is bool; assert e["lastTs"] > 0' \
  && ok "/api/office events.seq・events.wired・events.lastTs" || ng "/api/office イベント情報が欠落"
# R90-H4: 言語切替の保存・キャッシュ失効を確認し、後続の日本語前提へ戻す。
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/lang $H_LOCAL \
  -H "Origin: http://127.0.0.1:$TPORT" -H "Content-Type: application/json" -d '{"lang":"en"}')
[ "$CODE" = "200" ] && ok "言語切替 en (200)" || ng "言語切替 en 失敗 (code=$CODE)"
curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/office \
  | python3 -c 'import sys,json; assert json.load(sys.stdin)["lang"] == "en"' \
  && ok "/api/office lang=en" || ng "/api/office に lang=en が反映されない"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/lang $H_LOCAL \
  -H "Origin: http://127.0.0.1:$TPORT" -H "Content-Type: application/json" -d '{"lang":"ja"}')
[ "$CODE" = "200" ] && ok "言語切替 ja に復元 (200)" || ng "言語切替 ja 復元失敗 (code=$CODE)"
# R90-D10: cx-（Codex）宛は inbox でなく `codex queue`（fake マーカー）へ。inbox にファイルができないことも見る。
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/instruct $H_LOCAL \
  -H "Origin: http://127.0.0.1:$TPORT" -H "Content-Type: application/json" -d '{"session":"cx-parent-a","text":"verify から"}')
if [ "$CODE" = "200" ] && grep -q '"thread": "parent-a"\|"thread":"parent-a"' "$VHOME/codex_queue.marker" 2>/dev/null \
   && [ ! -f "$VHOME/.claude/office_inbox/cx-parent-a.json" ]; then
  ok "cx- 宛は codex queue へ（inbox にファイルなし）"
else
  ng "cx- 宛の配達が不正 (code=$CODE marker=$(cat "$VHOME/codex_queue.marker" 2>/dev/null))"
fi
# R90-D11: 雇う＝登録済みプロジェクト（projects_index）だけ。fake マーカーに cwd/prompt/name が残る。未登録 projectId は denied。
HIRE_PID=$(python3 -c 'import hashlib,unicodedata,sys; print(hashlib.sha1(unicodedata.normalize("NFC","/Users/test/demo-project").encode()).hexdigest()[:12])')
CODE=$(curl -s -o "$VHOME/hire.out" -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/hire $H_LOCAL \
  -H "Origin: http://127.0.0.1:$TPORT" -H "Content-Type: application/json" -d "{\"projectId\":\"$HIRE_PID\",\"prompt\":\"verify から雇う\",\"name\":\"verify-bot\"}")
if [ "$CODE" = "200" ] && grep -q '"name": "verify-bot"\|"name":"verify-bot"' "$VHOME/hire.marker" 2>/dev/null; then
  ok "雇う: 登録済み projectId → claude --bg（fake マーカー）"
else
  ng "雇う: 配線が不正 (code=$CODE out=$(cat "$VHOME/hire.out" 2>/dev/null | head -c 160))"
fi
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/hire $H_LOCAL \
  -H "Origin: http://127.0.0.1:$TPORT" -H "Content-Type: application/json" -d '{"projectId":"0123456789ab","prompt":"x"}')
[ "$CODE" != "200" ] && ok "雇う: 未登録 projectId は拒否 ($CODE)" || ng "雇う: 未登録 projectId が通ってしまう"
curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/office \
  | python3 -c 'import sys,json; assert json.load(sys.stdin)["lang"] == "ja"' \
  && ok "/api/office lang=ja に復元" || ng "/api/office の lang=ja 復元失敗"
# R3: ローカルパス一覧はCSRF必須。6時間窓外の古いプロジェクトも返す。
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:$TPORT/api/projects)
[ "$CODE" = "403" ] && ok "R3 projects CSRFガード (ヘッダ無403)" || ng "R3 projects CSRF失敗 (code=$CODE)"
PROJECT_LIST=$(curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/projects)
echo "$PROJECT_LIST" | grep -q -- "-Users-test-old-project" \
  && ok "R3 全プロジェクト一覧 (8日前を含む)" || ng "R3 古いプロジェクト欠落: $(echo "$PROJECT_LIST" | head -c 160)"
# 既存 launch_claude のテスト注入口で、課金なしにTerminal起動経路まで確認。
rm -f "$LAUNCH_MARKER"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/projects/launch $H_LOCAL \
  -H "Content-Type: application/json" -d "{\"path\":\"$VHOME/pickme\"}")
[ "$CODE" = "200" ] && [ -f "$LAUNCH_MARKER" ] \
  && ok "R3 project launch (200+マーカー生成)" || ng "R3 project launch失敗 (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/instruct $H_LOCAL \
  -H "Content-Type: application/json" -d '{"session":"sess-verify0001","text":"verify指示"}')
[ "$CODE" = "200" ] && [ -f "$VHOME/.claude/office_inbox/sess-verify0001.json" ] \
  && ok "投函API正常系 (200+ファイル生成)" || ng "投函API正常系失敗 (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/instruct $H_LOCAL \
  -H "Content-Type: application/json" -d '{"session":"../evil","text":"x"}')
[ "$CODE" = "400" ] && ok "投函API不正session拒否 (400)" || ng "不正session拒否失敗 (code=$CODE)"
# CSRFガード: X-Office-Local ヘッダ無しのPOSTは403（別オリジンWebページ由来を弾く）
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/project/new \
  -H "Content-Type: application/json" -d "{\"path\":\"$VHOME/curltest\",\"name\":\"x\"}")
[ "$CODE" = "403" ] && ok "CSRFガード: ヘッダ無しPOST拒否 (403)" || ng "CSRFガード失敗 (code=$CODE)"
# DNSリバインディングガード: ループバック以外のHostは403
CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "Host: evil.example" http://127.0.0.1:$TPORT/api/office)
[ "$CODE" = "403" ] && ok "Hostガード: 非ループバックHost拒否 (403)" || ng "Hostガード失敗 (code=$CODE)"
# M4: GET /api/office もCSRFゲート（ヘッダ無し＝別オリジンのdrive-byを拒否・res_summaryの外部HTTP副作用を防ぐ）
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:$TPORT/api/office)
[ "$CODE" = "403" ] && ok "M4 GET /api/office CSRFガード (ヘッダ無403)" || ng "M4 /api/office CSRF失敗 (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Office-Local: 1" http://127.0.0.1:$TPORT/api/office)
[ "$CODE" = "200" ] && ok "M4 GET /api/office ヘッダ有り200" || ng "M4 /api/office 正常系失敗 (code=$CODE)"
# R143-S1a-2 ▶ boss: まとめは GET（loopback＋CSRF）・POST は Origin 必須・office_json に boss の鍵が無い（正本= docs/boss.md）
CODE=$(curl -s -o /dev/null -w "%{http_code}" $H_LOCAL "http://127.0.0.1:$TPORT/api/boss/brief")
[ "$CODE" = "200" ] && ok "R143 GET /api/boss/brief (200)" || ng "R143 /api/boss/brief 失敗 (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "http://127.0.0.1:$TPORT/api/boss/event" $H_LOCAL \
  -H "Content-Type: application/json" -d '{"ev":"open","via":"row"}')
[ "$CODE" = "403" ] && ok "R143 /api/boss/ の POST は Origin 必須 (403)" || ng "R143 Origin なしの boss の POST が通った (code=$CODE)"
curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/office | python3 -c 'import sys,json; assert "boss" not in json.load(sys.stdin)' \
  && ok "R143 office_json に boss の鍵が無い" || ng "R143 office_json に boss の鍵がある"
# R86-H: 承認・質問への回答経路（掲示が無ければ開かない・CSRF配下・allowはローカルのみ）
# R100-0: 掲示と回答は 1 件ごと（<session>.<askId>.json）・回答 API は askId で 1 件を指す・Origin 必須（ブラウザの画面から）
mkdir -p "$VHOME/.claude/office_approvals"
ASK_V="0123456789abcdef0123456789abcdef"
RES=$(curl -s -X POST http://127.0.0.1:$TPORT/api/approval/reply $H_LOCAL -H "$H_ORIGIN" \
  -H "Content-Type: application/json" -d "{\"session\":\"sess-verify0001\",\"behavior\":\"allow\",\"askId\":\"$ASK_V\"}")
echo "$RES" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] is False, d' \
  && ok "R86-H 掲示が無いセッションへは回答できない（押せて届かない嘘を作らない）" \
  || ng "R86-H 掲示無しなのに回答を受理した: $(echo "$RES" | head -c 80)"
python3 -c 'import json,sys,time; p,a=sys.argv[1:3]; json.dump({"session":"sess-verify0001","askId":a,"tool":"Bash","kind":"permission","title":"git push","options":[],"ts":time.time(),"deadline":time.time()+600,"pid":1}, open(p,"w"))' \
  "$VHOME/.claude/office_approvals/sess-verify0001.$ASK_V.json" "$ASK_V"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/approval/reply $H_LOCAL \
  -H "Content-Type: application/json" -d "{\"session\":\"sess-verify0001\",\"behavior\":\"allow\",\"askId\":\"$ASK_V\"}")
[ "$CODE" = "403" ] && ok "R100-0 回答APIは Origin 必須（X-Office-Local だけの curl は403）" || ng "R100-0 Origin無しの回答が通った (code=$CODE)"
RES=$(curl -s -X POST http://127.0.0.1:$TPORT/api/approval/reply $H_LOCAL -H "$H_ORIGIN" \
  -H "Content-Type: application/json" -d '{"session":"sess-verify0001","behavior":"allow"}')
echo "$RES" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] is False, d' \
  && ok "R100-0 askId の無い回答は受け付けない（どの 1 件か分からない）" \
  || ng "R100-0 askId 無しの回答を受理した: $(echo "$RES" | head -c 80)"
RES=$(curl -s -X POST http://127.0.0.1:$TPORT/api/approval/reply $H_LOCAL -H "$H_ORIGIN" \
  -H "Content-Type: application/json" -d "{\"session\":\"sess-verify0001\",\"behavior\":\"allow\",\"askId\":\"$ASK_V\"}")
echo "$RES" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"], d' \
  && [ -f "$VHOME/.claude/office_approvals/sess-verify0001.$ASK_V.reply.json" ] \
  && python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["behavior"]=="allow" and d["src"]=="local" and d["askId"]==sys.argv[2], d' \
     "$VHOME/.claude/office_approvals/sess-verify0001.$ASK_V.reply.json" "$ASK_V" \
  && ok "R86-H 許可: reply(allow/local/askId) を実ファイルで書く" || ng "R86-H 許可の書き込み失敗: $RES"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/approval/reply \
  -H "Content-Type: application/json" -d '{"session":"sess-verify0001","behavior":"allow"}')
[ "$CODE" = "403" ] && ok "R86-H 回答APIのCSRFガード (ヘッダ無403)" || ng "R86-H 回答API CSRF失敗 (code=$CODE)"
rm -f "$VHOME/.claude/office_approvals/sess-verify0001.$ASK_V.json" \
      "$VHOME/.claude/office_approvals/sess-verify0001.$ASK_V.reply.json"
# R86-B: 会話ビューア＝本文を返す唯一の経路（office_json非搭載・CSRF配下・未知=200空・不正=400）
DLG=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/dialog?session=sess-verify0001")
echo "$DLG" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] and len(d["messages"])>=1 and d["messages"][0]["role"] in ("user","ai"), d' \
  && ok "R86-B dialog 正常200+messages" || ng "R86-B dialog 取得失敗: $(echo "$DLG" | head -c 80)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$TPORT/api/session/dialog?session=sess-verify0001")
[ "$CODE" = "403" ] && ok "R86-B dialog CSRFガード (ヘッダ無403)" || ng "R86-B dialog CSRF失敗 (code=$CODE)"
DLG=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/dialog?session=sess-nothere99")
echo "$DLG" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] and d["messages"]==[], d' \
  && ok "R86-B dialog 未知session=200+空 (console error回避)" || ng "R86-B dialog 未知sessionの応答が不正"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/dialog?session=..%2Fevil")
[ "$CODE" = "400" ] && ok "R86-B dialog 形式不正=400 (トラバーサル拒否)" || ng "R86-B dialog 不正session拒否失敗 (code=$CODE)"
# R86-C: depth は**列挙**（bytes/limitの直接指定を受けない）＝任意サイズ読みが構造的に不可能
D2=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/dialog?session=sess-verify0001&depth=2")
echo "$D2" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["depth"]==2 and isinstance(d["hasMore"],bool) and d["maxDepth"]>=2, d' \
  && ok "R86-C dialog depth=2 (depth/maxDepth/hasMore を返す)" || ng "R86-C dialog depth応答が不正: $(echo "$D2" | head -c 80)"
for BAD in 9 abc 1.5 -1; do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/dialog?session=sess-verify0001&depth=$BAD")
  [ "$CODE" = "400" ] || ng "R86-C dialog depth=$BAD を拒否しない (code=$CODE)"
done
ok "R86-C dialog 列挙外depth(9/abc/1.5/-1)=400"
D0=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/dialog?session=sess-verify0001&depth=0")
python3 -c '
import json,sys
d0=json.loads(sys.argv[1]); d2=json.loads(sys.argv[2])
a,b=d0["messages"],d2["messages"]
assert len(b)>=len(a) and (not a or a==b[-len(a):]), "深いdepthが浅いdepthのsuffixでない"
' "$D0" "$D2" && ok "R86-C dialog 深いdepthは浅いdepthのsuffix (置換で会話が飛ばない)" \
  || ng "R86-C dialog suffix性が破れている"
# R121: 作業ビューの行（office_term の行＝スマホの封書 term と同じ形）。門は dialog と同じ（CSRF 配下・未知=200 空・不正=400）
ACT=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/activity?session=sess-verify0001")
echo "$ACT" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] and d["rows"] and d["reset"] is True and d["cur"]["off"]>0 and all("k" in r for r in d["rows"]), d' \
  && ok "R121 activity 正常200+rows+cur" || ng "R121 activity 取得失敗: $(echo "$ACT" | head -c 80)"
CUR=$(echo "$ACT" | python3 -c 'import sys,json; c=json.load(sys.stdin)["cur"]; print("%d:%s" % (c["off"], c["h"]))')
ACT2=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/activity?session=sess-verify0001&after=$CUR")
echo "$ACT2" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] and d["rows"]==[] and d["reset"] is False, d' \
  && ok "R121 activity after=cur は差分（新しい行なし・reset なし）" || ng "R121 activity の差分が不正: $(echo "$ACT2" | head -c 80)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$TPORT/api/session/activity?session=sess-verify0001")
[ "$CODE" = "403" ] && ok "R121 activity CSRFガード (ヘッダ無403)" || ng "R121 activity CSRF失敗 (code=$CODE)"
ACT3=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/activity?session=sess-nothere99")
echo "$ACT3" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d["ok"] and d["rows"]==[], d' \
  && ok "R121 activity 未知session=200+空" || ng "R121 activity 未知sessionの応答が不正"
BADA=0
for Q in "session=..%2Fevil" "session=sess-verify0001&after=0:zz" "session=sess-verify0001&before=1:abc"; do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/session/activity?$Q")
  [ "$CODE" = "400" ] || { BADA=1; echo "    ! $Q → $CODE"; }
done
[ "$BADA" = 0 ] && ok "R121 activity 形式不正の session・カーソル=400" || ng "R121 activity 不正な問い合わせを受理した"
curl -s http://127.0.0.1:$TPORT/ | grep -q "AI Office" && ok "GET / 200+HTMLマーカー" || ng "トップページ異常"
# R52: 旧UIは削除済み＝?ui=legacy でも新UI(boot.html)が返ること（旧ページの残骸を配らない）
curl -s http://127.0.0.1:$TPORT/ | grep -q 'id="bootstate"' \
  && ok "R50 / は新UI(boot.html)" || ng "R50 / が新UIを返していない"
curl -s "http://127.0.0.1:$TPORT/?ui=legacy" | grep -q 'id="bootstate"' \
  && ok "R52 ?ui=legacy も新UI（旧UI削除済み）" || ng "R52 ?ui=legacy が旧UI残骸を返した"
# /ui/ 静的ルート: 配れるもの / 配ってはいけないもの
UI_JS=$(curl -s -o /dev/null -w "%{http_code} %{content_type}" http://127.0.0.1:$TPORT/ui/core/world.js)
[ "$UI_JS" = "200 text/javascript; charset=utf-8" ] \
  && ok "R50 /ui 静的配信 (200+MIME)" || ng "R50 /ui 静的配信 異常 ($UI_JS)"
UI_ESC=0
for BADPATH in "/ui/%2e%2e/server/office_server.py" "/ui/%2e%2e/%2e%2e/etc/passwd" "/ui/office_page.html.bak" "/ui/"; do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$TPORT$BADPATH")
  [ "$CODE" = "404" ] || { UI_ESC=1; echo "    ! $BADPATH → $CODE"; }
done
[ "$UI_ESC" = "0" ] && ok "R50 /ui パストラバーサル・未知拡張子を拒否" || ng "R50 /ui の閉じ込めが破れている"
# P1: ➕新プロジェクトAPI（picker/config/launchは全てモック注入）
R=$(curl -s -X POST http://127.0.0.1:$TPORT/api/project/pick $H_LOCAL)
echo "$R" | grep -q '"ok": true' && echo "$R" | grep -q "pickme" \
  && ok "P1 pick API (OFFICE_PICK_DIRモック)" || ng "P1 pick API失敗: $R"
# curl登録は curltest（UIフロー用 pickme とは別フォルダ＝UIが確実に新規入社になる）
R=$(curl -s -X POST http://127.0.0.1:$TPORT/api/project/new $H_LOCAL -H "Content-Type: application/json" \
  -d "{\"path\":\"$VHOME/curltest\",\"name\":\"検証部\",\"role\":\"P1テスト\"}")
echo "$R" | grep -q '"ok": true' && grep -q "検証部" "$VHOME/office_config.json" \
  && ok "P1 新プロジェクト登録 (configにエントリ増)" || ng "P1 登録失敗: $R"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/project/new $H_LOCAL \
  -H "Content-Type: application/json" -d '{"path":"/no/such/dir9","name":"x"}')
[ "$CODE" = "400" ] && ok "P1 不正パス拒否 (400)" || ng "P1 不正パス拒否失敗 (code=$CODE)"
# 型不正パス（数値）も400を返す（接続断にしない）
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/project/new $H_LOCAL \
  -H "Content-Type: application/json" -d '{"path":123,"name":"x"}')
[ "$CODE" = "400" ] && ok "P1 型不正パス拒否 (400)" || ng "P1 型不正パス拒否失敗 (code=$CODE)"
# P3: スマホ連携ペアリングAPI（new→list secret無→revoke／台帳600／CSRF）
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/pair/new $H_LOCAL -H "Content-Type: application/json" -d '{"label":"x"}')
[ "$CODE" = "403" ] && ok "R100-0 pair/new は Origin 必須（X-Office-Local だけの curl は403）" || ng "R100-0 Origin無しで pair/new が通った (code=$CODE)"
R=$(curl -s -X POST http://127.0.0.1:$TPORT/api/pair/new $H_LOCAL -H "$H_ORIGIN" -H "Content-Type: application/json" -d '{"label":"iPhoneテスト"}')
DID=$(echo "$R" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("device_id",""))' 2>/dev/null)
echo "$R" | grep -q '"secret"' && echo "$R" | grep -q "/app#" && [ -n "$DID" ] \
  && ok "P3 pair/new (device+secret+pairUrl返却)" || ng "P3 pair/new失敗: $R"
grep -q "iPhoneテスト" "$VHOME/notify.txt" 2>/dev/null \
  && ok "R100-0 スマホの登録は Mac に通知（物理確認を通った後）" || ng "R100-0 登録の通知が無い"
# P6: 中継設定済み(make_homeがoffice_relay.jsonをseed)なので pair/new は QR SVG も返す
echo "$R" | python3 -c 'import sys,json; s=json.load(sys.stdin).get("qrSvg",""); sys.exit(0 if s.startswith("<svg") and "<path" in s else 1)' 2>/dev/null \
  && ok "P6 pair/new QR SVG生成 (vendored segno)" || ng "P6 QR SVG欠落: $(echo "$R" | head -c 120)"
PERM=$(python3 -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777)[-3:])' "$VHOME/.claude/office_devices.json" 2>/dev/null)
[ "$PERM" = "600" ] && ok "P3 台帳 chmod 600" || ng "P3 台帳権限が600でない (perm=$PERM)"
L=$(curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/pair/list)
echo "$L" | grep -q "$DID" && ! echo "$L" | grep -q '"secret"' \
  && ok "P3 pair/list (secret伏字)" || ng "P3 pair/list secret露出orDevice欠落: $L"
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:$TPORT/api/pair/list)
[ "$CODE" = "403" ] && ok "P3 pair/list CSRFガード (ヘッダ無403)" || ng "P3 pair/list CSRF失敗 (code=$CODE)"
curl -s -X POST http://127.0.0.1:$TPORT/api/pair/revoke $H_LOCAL -H "$H_ORIGIN" -H "Content-Type: application/json" -d "{\"device_id\":\"$DID\"}" >/dev/null
curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/pair/list | python3 -c 'import sys,json; ds=json.load(sys.stdin)["devices"]; sys.exit(0 if ds and ds[0]["revoked"] else 1)' \
  && ok "P3 pair/revoke (revoked=true)" || ng "P3 pair/revoke 効かず"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/pair/new \
  -H "Content-Type: application/json" -d '{"label":"x"}')
[ "$CODE" = "403" ] && ok "P3 pair CSRFガード (ヘッダ無403)" || ng "P3 pair CSRF失敗 (code=$CODE)"

# リソースモニター: /api/status_board（CSRF必須GET）が providers を返し、codex fixtureの usedPercent と 台帳エントリが載る
SB=$(curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/status_board)
echo "$SB" | python3 -c 'import sys,json; d=json.load(sys.stdin); ids=[p["id"] for p in d["providers"]]; assert "codex" in ids and "claude" in ids and "higgsfield" in ids, ids; cx=[p for p in d["providers"] if p["id"]=="codex"][0]; assert abs(cx["usedPercent"]-42.5)<0.01, cx; print("  ✓ status_board (codex 42.5%・台帳・claude)")' && ok "リソースモニターAPI" || ng "status_board API異常: $(echo "$SB" | head -c 160)"
# ヘッダ無しGETは403（CSRFガード）
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:$TPORT/api/status_board)
[ "$CODE" = "403" ] && ok "status_board CSRFガード (403)" || ng "status_board CSRF失敗 (code=$CODE)"
# 台帳POST（upsert）→ 反映
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/status_board/ledger $H_LOCAL -H "Content-Type: application/json" -d '{"op":"upsert","entry":{"id":"xapi","label":"X API","plan":"従量","remaining":0,"total":100,"unit":"cr"}}')
[ "$CODE" = "200" ] && ok "台帳 upsert (200)" || ng "台帳 upsert失敗 (code=$CODE)"
# 連携設定: status GETはCSRF必須、キー保存は値を応答・ログへ出さずファイル生成だけ確認
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:$TPORT/api/keys/status)
[ "$CODE" = "403" ] && ok "keys/status CSRFガード (ヘッダ無403)" || ng "keys/status CSRF失敗 (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/keys/set $H_LOCAL \
  -H "Content-Type: application/json" -d '{"name":"OPENAI_API_KEY","value":"sk-verify-keys-smoke-123456"}')
[ "$CODE" = "200" ] && grep -q '^OPENAI_API_KEY=' "$VHOME/.claude/office_secrets" \
  && ok "keys/set (200+office_secrets行生成)" || ng "keys/set失敗 (code=$CODE)"

# R105: β の診断情報。ヘッダ無しは 403・ローカル UI からは数と状態だけ（パス・本文を含まない）
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:$TPORT/api/diagnostics)
[ "$CODE" = "403" ] && ok "diagnostics CSRFガード (ヘッダ無403)" || ng "diagnostics CSRF失敗 (code=$CODE)"
DIAG=$(curl -s $H_LOCAL http://127.0.0.1:$TPORT/api/diagnostics)
if echo "$DIAG" | python3 -c 'import json,sys; t=json.load(sys.stdin)["text"]; assert "AI Office" in t and "/Users/" not in t and "sess-" not in t, t' 2>/dev/null; then
  ok "diagnostics: 版と数だけ（パス・セッション ID なし）"
else
  ng "diagnostics の中身が想定外: ${DIAG:0:200}"
fi

# 2026-08-10 ライセンス廃止: 鍵が無くても有料だった機能（中継/pair/コスト）が全員に開く。
CODE=$(curl -s -o /dev/null -w "%{http_code}" $H_LOCAL http://127.0.0.1:$TPORT/api/status_board)
[ "$CODE" = "200" ] && ok "ライセンス廃止: 鍵無しで status_board 200" || ng "status_boardが開かない (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST http://127.0.0.1:$TPORT/api/pair/new $H_LOCAL -H "$H_ORIGIN" \
  -H "Content-Type: application/json" -d '{"label":"nolic"}')
[ "$CODE" = "200" ] && ok "ライセンス廃止: 鍵無しで pair/new 200" || ng "pair/newが開かない (code=$CODE)"
CODE=$(curl -s -o /dev/null -w "%{http_code}" $H_LOCAL http://127.0.0.1:$TPORT/api/external/openclaw)
[ "$CODE" = "200" ] && ok "全ソース利用: /api/external/openclaw 200" || ng "openclaw APIが開かない (code=$CODE)"

# R42.3: OpenClaw契約statusを既定パス($VHOME/.claude/openclaw_status.json)へ設置→oc-社員がマージされる
# （external viewは60秒キャッシュがありレースするため、office_json側の2秒キャッシュだけで検査）
python3 - "$VHOME" <<'EOF'
import json, sys, time
from pathlib import Path
raw = json.loads(Path("tests/fixtures/openclaw_status.json").read_text(encoding="utf-8"))
raw["generatedAt"] = time.time()
p = Path(sys.argv[1]) / ".claude" / "openclaw_status.json"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps(raw), encoding="utf-8")
EOF
sleep 2.2
# R115-S1: daemon は時間切れの後の GET に前の値を即返し、裏で走査し直す（stale-while-revalidate）＝1 回目は設置の前の
# 値のことがある。裏の走査が終わるまで最大 3 秒だけ読み直す（下の断定は前と同じ）
for _r423 in $(seq 1 15); do
  API=$(curl -s -H "X-Office-Local: 1" http://127.0.0.1:$TPORT/api/office)
  echo "$API" | python3 -c 'import sys,json; d=json.load(sys.stdin); sys.exit(0 if sum(e.get("external")=="openclaw" for e in d["employees"])==3 else 1)' 2>/dev/null && break
  sleep 0.2
done
echo "$API" | python3 -c 'import sys,json; d=json.load(sys.stdin); oc=[e for e in d["employees"] if e.get("external")=="openclaw"]; assert len(oc)==3, [e.get("session") for e in d["employees"]]; assert all(e["session"].startswith("oc-") and e["lastSaid"]=="" and e["cwd"]=="" for e in oc), oc; print("  ✓ R42.3 oc-社員3体がoffice_jsonへマージ (本文フィールドは空)")' \
  || ng "R42.3 oc-社員マージ失敗: $(echo "$API" | head -c 200)"
rm -f "$VHOME/.claude/openclaw_status.json"
sleep 2.2

sec "6/8"
echo "▶ 6/8 受信フックのパイプテスト"
HDIR=$(mktemp -d)
mkdir -p "$HDIR/.claude/office_inbox"
printf '{"text":"hookテスト","ts":1}' > "$HDIR/.claude/office_inbox/hooktest-session-01.json"
OUT=$(echo '{"session_id":"hooktest-session-01"}' | OFFICE_HOME="$HDIR" bash hooks/office-inbox-wait.sh)
RC=$?
[ "$RC" = "2" ] && echo "$OUT" | grep -q "📨" && ok "配達 → exit 2 + 📨" || ng "配達テスト失敗 (rc=$RC)"
OUT=$(echo '{"session_id":"hooktest-session-02"}' | OFFICE_HOME="$HDIR" OFFICE_WAIT_LOOPS=2 OFFICE_WAIT_INTERVAL=0 bash hooks/office-inbox-wait.sh)
[ "$?" = "0" ] && ok "空inboxタイムアウト → exit 0" || ng "タイムアウト系失敗"
# R90-D4: イベント記録 hook（本文を書かない・失敗は無出力 exit 0）
EVOUT=$(printf '%s' '{"session_id":"hooktest-session-03","hook_event_name":"PostToolUse","cwd":"/Users/x/secret","tool_name":"Edit","tool_input":{"file_path":"/Users/x/secret/report.md","new_string":"TOKEN=abc"},"tool_response":{"content":"secret body"}}' \
  | OFFICE_HOME="$HDIR" bash hooks/office-event.sh 2>&1); EVRC=$?
EVLINE=$(cat "$HDIR"/.claude/office_events/*.jsonl 2>/dev/null | head -1)
if [ "$EVRC" = "0" ] && [ -z "$EVOUT" ] && printf '%s' "$EVLINE" | grep -q '"tgt":"report.md"' \
   && ! printf '%s' "$EVLINE" | grep -qE 'secret|TOKEN|/Users/x'; then
  ok "イベント記録 hook: basename だけ記録・本文/パスなし・無出力 exit 0"
else
  ng "イベント記録 hook の記録内容が不正 (rc=$EVRC out='$EVOUT' line='$EVLINE')"
fi
EVOUT=$(printf '%s' '{"session_id":"hooktest-session-03","hook_event_name":"PostToolUse","cwd":"/w","tool_name":"Bash","tool_input":{"command":"git commit -m secret-msg"}}' \
  | OFFICE_HOME="$HDIR" bash hooks/office-event.sh 2>&1)
EVLINE=$(cat "$HDIR"/.claude/office_events/*.jsonl 2>/dev/null | tail -1)
printf '%s' "$EVLINE" | grep -q '"kind":"git:commit"' && ! printf '%s' "$EVLINE" | grep -q 'secret-msg' \
  && ok "イベント記録 hook: git commit は分類のみ（コマンド本文なし）" || ng "イベント記録 hook: git 分類が不正 ('$EVLINE')"
EVOUT=$(printf '%s' '{not json' | OFFICE_HOME="$HDIR" bash hooks/office-event.sh 2>&1); EVRC=$?
[ "$EVRC" = "0" ] && [ -z "$EVOUT" ] && [ "$(cat "$HDIR"/.claude/office_events/*.jsonl | wc -l | tr -d ' ')" = "2" ] \
  && ok "イベント記録 hook: 壊れた入力は無出力 exit 0（追記なし）" || ng "イベント記録 hook: 壊れ入力の扱いが不正 (rc=$EVRC)"
rm -rf "$HDIR"

sec "7/8"
echo "▶ 7/8 UIスモーク (Playwright)"
# UIスモーク用Playwright Python: env(VENV_PY) > verify.local(gitignore・ローカル環境固有) > リポ内venv > playwright入りシステムpython
[ -f verify.local ] && . ./verify.local
VENV_PY="${VENV_PY:-}"
if [ ! -x "$VENV_PY" ]; then
  VENV_PY=""
  for candidate in ./.venv/bin/python ./venv/bin/python; do
    if [ -x "$candidate" ] && "$candidate" -c 'import playwright' >/dev/null 2>&1; then
      VENV_PY="$candidate"
      break
    fi
  done
fi
if [ -z "$VENV_PY" ]; then
  for command_name in python3 python; do
    candidate=$(command -v "$command_name" 2>/dev/null || true)
    if [ -n "$candidate" ] && [ -x "$candidate" ] \
      && "$candidate" -c 'import playwright' >/dev/null 2>&1; then
      VENV_PY="$candidate"
      break
    fi
  done
fi
export VENV_PY
if [ "${SKIP_UI:-}" = "1" ]; then
  echo "  - SKIP_UI=1 で省略"
elif [ -x "$VENV_PY" ] && "$VENV_PY" -c 'import playwright' >/dev/null 2>&1 \
  && "$VENV_PY" -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(); b.close(); p.stop()' >/dev/null 2>&1; then
  mkdir -p tests/artifacts
  # UIスモークの実行器: 失敗時1回だけリトライ（SwiftShader稀死・▶7が8本連続になった
  # フル実行の負荷で毎回別のスモークが落ちる実測フレークへの対策。ui_shot の3回リトライと
  # 同じ思想＝実回帰は2回連続で落ちるので赤のまま）。PIPESTATUSで判定＝sedのexit0に握り潰させない
  run_ui() {
    local label="$1"; shift
    "$@" | sed 's/^/  /'
    local rc=${PIPESTATUS[0]}
    if [ "$rc" != "0" ]; then
      echo "  ↻ ${label}: リトライ（フレーク対策・1回だけ）"
      "$@" | sed 's/^/  /'
      rc=${PIPESTATUS[0]}
    fi
    [ "$rc" = "0" ] || ng "${label}失敗 (exit $rc)"
  }
  # R52: 旧UI(?ui=legacy)削除に伴い legacy 3本（ui_smoke/edition_smoke/i18n_smoke）は退役。
  # 後継カバレッジ= P1入社フロー→ui_admin_smoke／全ソース表示→test_office_data+▶5 curl／
  # 日本語カナリア→i18n_iso_smoke（新UI・下で常設）
  # R50: 両スタイルが同じ意味を返すか（見た目は別物・情報は同一）＋ inject が本当に効いているか
  run_ui "R50 UI契約テスト" "$VENV_PY" tests/ui_contract.py
  # R50 P6: 操作系（❗回答/コンポーズが office_inbox へ実投函されるか＝配達経路入口の機械証明）
  run_ui "R50 操作系スモーク" "$VENV_PY" tests/ui_ops_smoke.py
  run_ui "R98 台帳（pixel）スモーク" "$VENV_PY" tests/pixel_smoke.py
  run_ui "R99 コックピット スモーク" "$VENV_PY" tests/cockpit_smoke.py
  run_ui "R122 明るい画面（会話・送信・許可・部屋・4 形状）" "$VENV_PY" tests/app_smoke.py
  # 2026-11-14: 本番で口（Bot）を 1 往復させる道具（tools/dogfood_door.py）を一時 home の daemon で回す＝画面が変わっても道具が黙って腐らない
  run_ui "出勤の口の 1 往復（本番で回す道具の自己検査）" "$VENV_PY" tools/dogfood_door.py --self-test
  # R99-P4-3: 形状の門（iPad 縦横・折りたたみ・スマホを has_touch＋touchscreen.tap で開き直し、❗ に答えられるかを見る）
  run_ui "R99 コックピット 形状の門（live 8 形状＋デモ 2 形状）" "$VENV_PY" tests/cockpit_shapes_smoke.py
  run_ui "R99 コックピット 端末（本物の pty）" "$VENV_PY" tests/cockpit_term_smoke.py
  # R106: PC 版を 5 つの視点で実際に使って（dogfood）見つけ、再現できた不具合の門（動き＝自動で次へ・空の状態・オフライン検知 等／見た目と入力＝キーボードの移動・複数行の指示・絞り込み・並べ替え 等）
  run_ui "R106 コックピットの動き（dogfood）" "$VENV_PY" tests/cockpit_r106_logic_smoke.py
  run_ui "R106 コックピットの見た目と入力（dogfood）" "$VENV_PY" tests/cockpit_r106_ui_smoke.py
  run_ui "R110 コックピットの見た目" "$VENV_PY" tests/cockpit_r110_ui_smoke.py
  run_ui "R111 コックピットの配置（入れ替え・境目・保存）" "$VENV_PY" tests/cockpit_r111_layout_smoke.py
  run_ui "R111 コックピットのペイン（分割・多重化・保存）" "$VENV_PY" tests/cockpit_r111_panes_smoke.py
  # R50: 管理フロー（➕新プロジェクト=config反映+起動マーカー / 📱ペアリング=台帳発行+失効）
  run_ui "R50 管理フロースモーク" "$VENV_PY" tests/ui_admin_smoke.py
  # R50提案2b: 初回体験（空オフィス導線・hook未設定バナー・?demo=1同梱world+投函ブロック）
  run_ui "R50 初回体験スモーク" "$VENV_PY" tests/ui_onboard_smoke.py
  # R80-B6: WebGL不可の環境（古いGPU/VM/リモートデスクトップ）でも仕事ができるか。
  # 配布すると必ず一定数いる環境で、以前は白画面＋英語の行き止まりだった
  run_ui "R97 公開デモ（静的ホスト・サーバー無し）" "$VENV_PY" tests/demo_site_smoke.py
  run_ui "R80 WebGL退避スモーク" "$VENV_PY" tests/ui_webgl_fallback_smoke.py \
    "http://127.0.0.1:$TPORT" tests/artifacts/ui_webgl_fallback.png
  # R50提案2c: 新UIの日本語文字カナリア（lang=en で日本語0・旧i18n_smokeの新UI版）
  run_ui "R50 新UI i18nカナリア" "$VENV_PY" tests/i18n_iso_smoke.py
  # A shared material must sample each seat's atlas tile in the actual framebuffer.
  run_ui "R90 席モニタ12色・日報分離スモーク" "$VENV_PY" tests/iso_screens_smoke.py
  # R91: 名札クリック=会話 / 🎨=1体だけ着せ替え（実 config と /api/office まで突き合わせる）
  run_ui "R91 アバター操作スモーク" "$VENV_PY" tests/ui_avatar_smoke.py
  # R50: 新UIのビジュアル回帰。自前でサーバーを立て /api/office を fixture で差し替えるので
  # 実セッションの状態に左右されない。バックエンドは SwiftShader 固定（実測でビット一致）。
  # R90-S1: 製品の見た目は iso（方向C）1本。
  # ★rc はパイプの直後に RC_SHOT へ取る。ng の引数の中で ${PIPESTATUS[0]} を読むと、直前の [ の
  #   終了コード（常に 1）が表示される（判定は正しいが exit の表示が嘘になる・R99 で揃えた）。
  "$VENV_PY" tools/ui_shot.py --style app --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R122 明るい画面のビジュアル回帰失敗 (exit $RC_SHOT)"
  # R143-S2a: ボスの行と報告パネル（固定の世界 boss＋tests/fixtures/boss/boss.json・?boss=open の見本）。app.png は行を出さないまま
  "$VENV_PY" tools/ui_shot.py --style app --world boss --query boss=open --name app_boss --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R143 ボスの報告のビジュアル回帰失敗 (exit $RC_SHOT)"
  # R143-S2b: ボスの下書きの枠（「あなたの番」の下の別枠・?boss=drafts の見本＝固定の世界 boss の下書き 2 本）。app_boss は枠を出さないまま
  "$VENV_PY" tools/ui_shot.py --style app --world boss --query boss=drafts --name app_boss_drafts --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R143 ボスの下書きの枠のビジュアル回帰失敗 (exit $RC_SHOT)"
  "$VENV_PY" tools/ui_shot.py --style iso --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R90 新UI(iso)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R90-U5: 配信モード（HUD 全隠し・字幕帯・❗バッジ・balanced フィット）。
  # 既定画面と別 golden なので、HUD を触った変更が配信を壊しても気づける。
  "$VENV_PY" tools/ui_shot.py --style iso --query "stream=1" --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R90 配信モードのビジュアル回帰失敗 (exit $RC_SHOT)"
  # R90-V7: 22体（本人の実運用と同数）の XL ティア。M だけ見ていると席あふれ・通路・
  # 名札の密集が回帰しても気づけない（本番で実際に踏んだ）。
  "$VENV_PY" tools/ui_shot.py --style iso --world xl22 --name xl22 --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R90 XLティア(22体)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R98-W1: 第 2 の様式 pixel（フロア帯 × 台帳）。iso と同じ fixture・別 golden＝HUD 分離の両側を見張る。
  # ★パイプの直後に PIPESTATUS を見る（間に別のパイプを挟むと前の門が消える＝別モデルレビューで実際に踏んだ）
  "$VENV_PY" tools/ui_shot.py --style pixel --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R98 台帳(pixel)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R98-W2: 22 プロジェクトの帯（机の pitch 16・ベンダー 3 種が並ぶ密度）。9 体だけ見ていると
  # 机あふれ・重なり・ベンダーの描き分けが回帰しても気づけない（iso の xl22 と同じ理由）。
  "$VENV_PY" tools/ui_shot.py --style pixel --world xl22 --name pixel_xl22 --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R98 帯(22体)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R98-W3: iPad 縦（834×1112）。狭い画面では部屋が縮んで倍率を保つ＝ここが ×1 に落ちると
  # ロボが 16×24 の実寸になり「何をしているか」が読めない（形状の門は pixel_smoke と二本立て）。
  # この 1 枚は 0.000% にならない: 2026-09-24 の実測で 0.318〜0.320%（閾値 0.5% に対して余裕は約 0.18%）。
  # HEAD の木でも 0.320%＝golden（09-20 撮影）の後の環境の文字の縁のずれが画面全体に散ったもので、
  # 撮るたびに ❗トレイの角が数画素揺れる分（golden-update SKILL に記録）もここに乗る。
  # 撮り直せば文字の縁の分は消える（トレイの角の揺れは残る・撮り直しは見た目の変更と同じコミットで）。
  "$VENV_PY" tools/ui_shot.py --style pixel --world xl22 --viewport 834x1112 --name pixel_834x1112 --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R98 帯(iPad 縦)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R99-A1: 第 3 の様式 cockpit（俯瞰ドット絵 × 台帳 × 端末 × 一覧）。golden は撮ってあったのに
  # ここで照合していなかった＝部屋の絵が壊れても機械が黙っていた。ui_shot は全画面 0.5% に加えて
  # 部屋の canvas をビット一致で見る（全画面の門ではポーズ 1 つの違いが見えない・tools/ui_shot.py の
  # STRICT_REGIONS・R/G/B のどれか 1 つでも違えば数える）。
  "$VENV_PY" tools/ui_shot.py --style cockpit --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R99 コックピットのビジュアル回帰失敗 (exit $RC_SHOT)"
  # R99 Phase 3: 部屋が詰まった絵（22 プロジェクト＝机が埋まり、受付に確認待ちの列と standby が並ぶ）。
  # basic の 9 体だけでは受付の列の詰め方と standby の並びが回帰しても写らない（iso/pixel の xl22 と同じ理由）。
  "$VENV_PY" tools/ui_shot.py --style cockpit --world cockpit_xl22 --name cockpit_xl22 --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R99 コックピット(22 プロジェクト)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R99 Phase 3: サーバーが実際に出す語彙を全部揃え、部屋に全員が入る固定ワールド
  # （tests/fixtures/world/cockpit.json・正本は tools/gen_cockpit_fixture.py）。basic/xl22 には語彙が
  # ほとんど無く、ポーズを足しても golden は「その人が居ない絵」を撮るだけ。何が揃っているかの番人は
  # ▶2b の node テスト（cockpit の固定ワールド）。あふれ（ピーク）の証明は cockpit_peak.json でそちらが持つ。
  # ★テストのファイル名は node --test の行にだけ書く（配線 lint は行頭 # のコメント行は読まないが、
  #   行末のコメントやメッセージの中の名前は字面で数える＝名前があるだけで「配線済み」になる）。
  "$VENV_PY" tools/ui_shot.py --style cockpit --world cockpit --name cockpit_fx --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R99 コックピット(固定ワールド)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R110: 本人の画面（32 インチ 4K・見た目 1920×1080）＝部屋が ×4 になり受付が部屋の下に来る形。1440×900 の cockpit.png は
  # 端末 80 桁を守るため ×3 のまま＝×4 の骨格 A はこの 1 枚でしか機械に固定されない。
  "$VENV_PY" tools/ui_shot.py --style cockpit --world cockpit --viewport 1920x1080 --name cockpit_1920x1080 --check | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R110 コックピット(1920×1080・部屋 ×4)ビジュアル回帰失敗 (exit $RC_SHOT)"
  # R99-A1: design/ のモック（委譲の作業場）を 4 形状で実際に開き、台帳と端末が潰れていないかを測る。
  # 文字列だけ見る design/check.py では配置の事故（1280×640 で台帳 1px）を通してしまう。所要 約 2 秒。
  if [ -d design ]; then
    run_ui "R99 design モックの配置（4 形状）" "$VENV_PY" design/measure.py
  elif [ -f tools/publish_snapshot.sh ]; then
    ng "R99 design/ が無い（開発ツリーでは design モックの配置の門は必須）"
  fi
  # R90: 方向Cの参照画像で較正した3D品質ゲート（docs/art-direction.md）。
  # R93-M1'（2026-09-14）: 常設ゲートを glass（G1 ラベンダー・グラスロフト）へ。c は retired（tools/style_score.py）。
  "$VENV_PY" tools/style_score.py --profile glass tests/artifacts/ui_iso_scene.png | sed 's/^/  /'
  RC_SHOT=${PIPESTATUS[0]}
  [ "$RC_SHOT" = "0" ] || ng "R90 3D品質ゲート未達 (iso/方向C) (exit $RC_SHOT)"
else
  echo "  - Playwright/Chromium venvなしまたは起動不可 → 省略（検収側で要実行）"
  UI_SKIPPED=1   # R95: worktree には verify.local が無く黙って省略される＝最終行で ⚠ を出す（SKIP_UI=1 の明示とは区別）
fi
# R52: 旧UIのスクショ差分ゲート(scene_diff.py)は退役（新UIのビジュアル回帰は
# ▶7 の ui_shot --check + style_score が常設で担う）
kill $SPID 2>/dev/null; wait $SPID 2>/dev/null
rm -rf "$VHOME"

sec "8/8"
echo "▶ 8/8 実データカナリア (トランスクリプト形式の変更検知)"
python3 - <<'EOF' || ng "カナリア失敗＝形式変更の疑い (docs/transcript-format.md 参照)"
import json, os, subprocess, sys, time
from pathlib import Path
proj = Path.home() / ".claude" / "projects"
recent = [f for d in proj.iterdir() if d.is_dir() for f in d.glob("*.jsonl")
          if time.time() - f.stat().st_mtime < 3 * 3600] if proj.is_dir() else []  # SHOW_WINDOW(3h)と同期
if not recent:
    print("  - 直近3時間のセッションなし → カナリア省略"); sys.exit(0)
out = subprocess.run(["python3", "server/office_server.py", "--dump"],
                     capture_output=True, text=True, timeout=60)
emps = json.loads(out.stdout)["employees"]
# R126: 数えるのは Claude のセッションだけ。Codex・OpenClaw・出勤の口の Bot が居ると、transcript の形が変わって
# Claude が 0 人になっても「1 人以上いる」で通ってしまう（この門の仕事は transcript の形の変化を見つけること）
n = sum(1 for e in emps if e.get("vendor") == "claude")
assert n > 0, "実データで Claude のセッション 0 人"
print(f"  ✓ 実データカナリア OK (Claude のセッション{n}人検出・全体{len(emps)}人)")

# R86-F 偽陽性カナリア: ❗「承認まち」は**人間に聞き得るツール**でしか立ってはいけない。
# 従来は「最後がtool_useのまま75秒」だけで立て、走っているだけのBashを承認まちと誤報していた
# （実測: 直近7日の❗159回中95回=60%が誤報。❗はPush/macOS通知/トリアージ/日報の共通トリガ）。
import importlib.util
spec = importlib.util.spec_from_file_location("office_canary", "server/office_server.py")
office = importlib.util.module_from_spec(spec); spec.loader.exec_module(office)
bad = []
for e in emps:
    if not e.get("approvalMin"):
        continue
    sess = e.get("session", "")
    if e.get("ask"):
        # R86-H: 掲示（PermissionRequest フックの一次情報）由来の❗は推測ではない＝この検査の対象外。
        # ★実データで確認: bypassPermissions でも ask ルール外の Bash が実際に許可を聞くことがある
        #   （実測 2026-08-28: `cd works && node -e ...` で8分ブロック）。つまり can_prompt の
        #   推測は**本物の承認まちを取りこぼす**方向にも外れる。掲示があるならそれが正しい。
        continue
    hit = list(office.PROJECTS.glob(f"*/{sess}.jsonl"))
    if not hit:
        continue
    mode, tool, tinput = "", "", {}
    for ln in office.tail_lines(hit[0]):
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if d.get("type") == "permission-mode" and isinstance(d.get("permissionMode"), str):
            mode = d["permissionMode"]
        if d.get("type") == "assistant":
            for b in ((d.get("message") or {}).get("content") or []):
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tool, tinput = b.get("name", ""), b.get("input") or {}
    if tool and not office.can_prompt(mode, tool, tinput):
        bad.append(f"{e.get('disp', sess)[:20]}/{mode}/{tool}")
assert not bad, f"❗の偽陽性: 聞かれ得ないツールで承認まちが立っている {bad}"
print(f"  ✓ R86-F ❗偽陽性カナリア OK (承認まち{sum(1 for e in emps if e.get('approvalMin'))}件は全て聞かれ得るツール)")
EOF

# R90-H3: 読む側の追加に先立って、本文を表示せずメタデータの形式を監視する。
for _canary in jobs codex events; do
  _canary_result=$(python3 - "$_canary" <<'EOF'
import datetime, json, os, sqlite3, sys, time
from contextlib import closing
from pathlib import Path

home = Path(os.environ.get("OFFICE_HOME") or Path.home())
kind = sys.argv[1]

def skip(message):
    print(message)
    sys.exit(3)

try:
    if kind == "jobs":
        count = 0
        for path in (home / ".claude/jobs").glob("*/state.json"):
            state = json.loads(path.read_text(encoding="utf-8"))
            updated = datetime.datetime.fromisoformat(state["updatedAt"].replace("Z", "+00:00"))
            if time.time() - updated.timestamp() >= 3 * 3600:
                continue
            # 2026-09-23: Claude Code の bg ジョブに "running" が増えた（実測・このカナリアが検出）。
            # 語彙が増えたら足す＝**黙って通さない**のがこの門の仕事。
            assert state["state"] in {"working", "running", "blocked", "done", "failed", "stopped"}, \
                f"未知のstate: {state['state']}"
            # 2026-10-09: 起動の前に blocked で止まった bg ジョブ（transcript をまだ作っていない）は linkScanPath の鍵が無い
            # （実測・このカナリアが検出）。読み手（server/source_claude_bg.py）は欠けを空として扱う＝blocked の欠けだけ許す。
            keys = ("sessionId",) if state["state"] == "blocked" and state.get("linkScanPath") is None else ("sessionId", "linkScanPath")
            for key in keys:
                assert isinstance(state.get(key), str) and state[key].strip(), f"{key} が空"
            count += 1
        if not count:
            skip("Claude bg カナリア省略（直近3時間のjobなし）")
        print(f"Claude bg カナリア OK ({count}件)")
    elif kind == "codex":
        schemas = {
            "state_5.sqlite": {
                "threads": {"id", "rollout_path", "updated_at", "source", "cwd", "archived"},
                "thread_spawn_edges": {"parent_thread_id", "child_thread_id", "status"},
            },
            "thread_history_1.sqlite": {
                "thread_turns": {"thread_id", "status", "started_at", "completed_at"},
            },
        }
        count = 0
        for filename, tables in schemas.items():
            path = home / ".codex" / filename
            if not path.is_file():
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                         uri=True, timeout=0.2)) as db:
                for table, required in tables.items():
                    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                    assert required <= columns, f"{table} 必須列欠落: {','.join(sorted(required - columns))}"
            count += 1
        if not count:
            skip("Codex sqlite カナリア省略（DBなし）")
        print(f"Codex sqlite カナリア OK ({count} DB・未作成DBは省略)")
    else:
        path = home / ".claude/office_events" / f"{datetime.date.today().isoformat()}.jsonl"
        if not path.is_file():
            skip("hook events カナリア省略（当日ファイルなし）")
        count = 0
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                event = json.loads(line)
                assert event["v"] == 1, "v が1ではない"
                for key in ("ev", "sid"):
                    assert isinstance(event.get(key), str) and event[key].strip(), f"{key} が空"
                count += 1
        print(f"hook events カナリア OK ({count}行)")
except sqlite3.OperationalError as exc:
    if "locked" in str(exc).lower() or "busy" in str(exc).lower():
        skip("Codex sqlite カナリア省略（ロック）")
    print("Codex sqlite カナリア失敗（DB操作エラー）")
    sys.exit(1)
except (OSError, ValueError, TypeError, KeyError, AttributeError, AssertionError, sqlite3.DatabaseError):
    # 本文やローカルパスを例外メッセージ経由でも出力しない。
    print(f"{kind} カナリア失敗（形式変更または読み取りエラー）")
    sys.exit(1)
EOF
)
  case $? in
    0) ok "$_canary_result" ;;
    3) echo "  - $_canary_result" ;;
    *) ng "$_canary_result" ;;
  esac
done

# R99-P4: 証拠列の分類の見張り。9/21〜9/23 は Bash が 1 日 1,400〜3,000 件あったのに hook の分類（git:commit／test）が
# 0 件のまま誰も気づかなかった（配備後に「分類件数 > 0」を見る手段が無かった）。本番の記録を読むだけ・本文なし。
# 本番の状態なので赤にはしない（木の欠陥ではない）。代わりに最終行の直前にも ⚠ を出す（▶8 の途中だけだと読み飛ばす）。
EVIDENCE_WARN=0
_ev_out=$(python3 tools/evidence_watch.py 2>&1)
case $? in
  0) ok "$_ev_out" ;;
  3) echo "  - $_ev_out" ;;
  4) echo "  ⚠ $_ev_out"; EVIDENCE_WARN=1 ;;
  *) ng "証拠列の分類の見張りが落ちた（python3 tools/evidence_watch.py で再現・例外にパスが載りうるので本文は出さない）" ;;
esac

# R144-M3-S1a: 実物の一覧（claude agents --json）の形のカナリア。interactive の全行が pid・uuid の sid・整数の startedAt を持ち、
# 行の数が ps 側の数え方（expected_rows）と ±1 で合う・印の lsof（U9）の形どおり。読み取りだけ（モデルは呼ばない・会話は起こさない）。
# 出すのは数とキーの名前と版だけ（名前・パス・id は出さない）。形違いは赤／claude が無い・会話が 0 本＝測れない（rc 2）は step 内の ⚠
# （最終行の ⚠ には混ぜない）／確かめの間に既定の設定が変わった（rc 3）は赤＝原因の切り分けが先。正本= docs/session-identity.md の 7 節
_probe_out=$(python3 tools/probe_cli.py --readonly 2>&1)
case $? in
  0) ok "agents カナリア OK（python3 tools/probe_cli.py --readonly が rc 0＝形は契約どおり・行の数は ps と ±1）" ;;
  2) echo "  ⚠ agents カナリア省略（測れない: claude が無い・照会の失敗・会話が 0 本）" ;;
  3) printf '%s\n' "$_probe_out" | sed 's/^/    /'; ng "agents カナリア: 確かめの間に既定の設定が変わった（原因の切り分けが先・python3 tools/probe_cli.py --readonly で再現）" ;;
  *) printf '%s\n' "$_probe_out" | sed 's/^/    /'; ng "agents カナリア失敗＝実物の一覧の形か数が契約と違う（python3 tools/probe_cli.py --readonly で再現・docs/session-identity.md）" ;;
esac

sec "9"
echo "▶ 9 中継E2E (P2・任意=RUN_RELAY=1のとき。通常は 4/8 の relay_agent 単体テストがロジックを担保)"
# R99-P4-5: 中継E2Eが検査した中身（Worker＝relay/src と DO の束縛＝relay/wrangler.jsonc、PWA の原本＝ui/pwa）の指紋。
# 前回 OK の後でここが 1 バイトでも変わったら、既定の verify を**赤**にする（⚠ だと 8 日放置された実績）。
# 内容のハッシュなので、checkout で触れただけ・元に戻しただけなら赤にしない。
relay_tree_fp(){
  python3 - <<'PYEOF'
import hashlib, os
h = hashlib.sha256()
def eat(p):
    h.update(p.encode("utf-8") + b"\0")
    with open(p, "rb") as f:
        h.update(f.read())
    h.update(b"\0")
for base in ("relay/src", "ui/pwa"):
    for dp, dns, fns in os.walk(base):
        dns[:] = sorted(d for d in dns if not d.startswith(".") and d != "__pycache__")
        for fn in sorted(f for f in fns if not f.startswith(".")):
            eat(os.path.join(dp, fn))
if os.path.exists("relay/wrangler.jsonc"):
    eat("relay/wrangler.jsonc")
else:
    h.update(b"relay/wrangler.jsonc\0<missing>\0")
print(h.hexdigest())
PYEOF
}
if [ "${RUN_RELAY:-}" = "1" ]; then
  if [ ! -d relay/node_modules ]; then
    ng "中継E2E要求(RUN_RELAY=1)だが relay/node_modules 無し（cd relay && npm install）"
  else
    # 指紋は E2E の**前**に取る（約 2 分の実行中に編集が入ると、E2E が見ていない中身を「通った」と記録してしまう）
    RELAY_FP0=$(relay_tree_fp)
    KAT_ALREADY=1 bash tests/relay_e2e.sh 2>&1 | tee /tmp/relay_e2e_out.txt | sed 's/^/  /'
    if [ "${PIPESTATUS[0]}" != "0" ]; then
      ng "中継E2E失敗"
    elif grep -q "Playwright無し→PWAスモーク省略" /tmp/relay_e2e_out.txt; then
      # スモークを省いた回で日時を更新すると「PWA を検査した」ことになってしまう（別モデルレビュー）
      echo "  ⚠ PWAスモークを省いた回なので鮮度は更新しない（VENV_PY に Playwright 入りの python を渡す）"
    elif [ "$(relay_tree_fp)" != "$RELAY_FP0" ]; then
      echo "  ⚠ 中継E2Eの実行中に relay/src・relay/wrangler.jsonc・ui/pwa が変わったので鮮度は記録しない（もう一度 RUN_RELAY=1 で通す）"
    else
      mkdir -p tests/artifacts && date +%s > tests/artifacts/.relay_e2e_ok   # 最後に通った日時（gitignore）
      echo "$RELAY_FP0" > tests/artifacts/.relay_e2e_ok.tree                # E2E が検査した中身の指紋（前後で一致を確かめた値）
      ok "中継E2Eの鮮度を記録した（指紋 ${RELAY_FP0:0:12}…）"
    fi
    rm -f /tmp/relay_e2e_out.txt
  fi
else
  echo "  - RUN_RELAY=1 で wrangler dev を使うE2Eを実行（例: RUN_RELAY=1 bash \"AI Office/verify.sh\"）"
  # R96-D3: この経路（PWA 3D スモークを含む）が赤いまま気づかれずに 1 日以上進んだ実績がある
  #（撤去した setTheme をスモークが呼び続けて例外死。通常の verify では走らないので見えなかった）。
  # 記録が無い（wrangler の無い環境・worktree・公開クローン）は ⚠ のまま＝全員は止めない。
  # R99-P4-5: 記録があるのに、その後で relay/src・relay/wrangler.jsonc・ui/pwa が変わっていたら**赤**（PWA と Worker の変更は
  # 既定の verify では誰も検査していない＝そのまま commit・配備できてしまう。前回 OK から 8 日の実績）。
  if [ -f tests/artifacts/.relay_e2e_ok ]; then
    RELAY_AGO=$(( ( $(date +%s) - $(cat tests/artifacts/.relay_e2e_ok) ) / 86400 ))
    if [ -f tests/artifacts/.relay_e2e_ok.tree ]; then
      if [ "$(relay_tree_fp)" != "$(cat tests/artifacts/.relay_e2e_ok.tree)" ]; then
        ng "中継E2Eを通した後で relay/src・relay/wrangler.jsonc・ui/pwa が変わった → RUN_RELAY=1 bash verify.sh で通す（PWA・Worker の変更は既定の verify では検査されない）"
      else
        ok "中継E2Eは今の relay/src・relay/wrangler.jsonc・ui/pwa で通っている（${RELAY_AGO} 日前）"
        [ "$RELAY_AGO" -ge 3 ] && echo "  ⚠ 中継E2Eを最後に通してから ${RELAY_AGO} 日。配備の前に RUN_RELAY=1 で 1 回通すこと"
      fi
    else
      # 指紋の無い旧い記録（R99-P4-5 より前）: 記録より新しいファイルで判定する（checkout で触れただけでも赤＝安全側）
      RELAY_NEWER=$(find relay/src ui/pwa relay/wrangler.jsonc -type f ! -name '.*' -newer tests/artifacts/.relay_e2e_ok 2>/dev/null | head -3 | tr '\n' ' ')
      if [ -n "$RELAY_NEWER" ]; then
        ng "中継E2Eを通した後で変わったファイルがある（${RELAY_NEWER}）→ RUN_RELAY=1 bash verify.sh で通す"
      else
        [ "$RELAY_AGO" -ge 3 ] && echo "  ⚠ 中継E2Eを最後に通してから ${RELAY_AGO} 日。配備の前に RUN_RELAY=1 で 1 回通すこと"
      fi
    fi
  else
    echo "  ⚠ この作業ツリーで中継E2Eを通した記録が無い（配備の前に RUN_RELAY=1 で 1 回）"
  fi
fi

sec "10"
echo "▶ 10 P4常駐の配線検査 (temp-deploy・実launchctlはしない)"
if lsof -ti tcp:$TPORT -sTCP:LISTEN >/dev/null 2>&1; then
  ng "P4 :$TPORT に先客（孤児サーバー）が居る — 停止してから再実行（嘘green防止のため▶10中断）"
else
DTMP=$(mktemp -d)
DHOME=$(python3 tests/make_home.py)
# (a) temp-deploy: exit code＋コード/データ配置＋余計なもの(tests/relay/キャッシュ)が入らない
AIOFFICE_DEST="$DTMP" bash macapp/install.sh >/dev/null 2>&1 || ng "P4 install(1回目) exit≠0"
[ -f "$DTMP/app/server/office_server.py" ] \
  && [ -f "$DTMP/app/server/mcp_office.py" ] && [ -f "$DTMP/app/tools/qr_gen.py" ] \
  && [ -f "$DTMP/app/tools/vendor/segno/encoder.py" ] && [ -f "$DTMP/data/office_config.json" ] \
  && ok "P4 deploy-copy (app/+data/・mcp/qr_gen/vendored segno同梱)" || ng "P4 deploy-copy失敗"
find "$DTMP/app" \( -name '__pycache__' -o -name 'tests' -o -name 'relay' -o -name 'node_modules' \) | grep -q . \
  && ng "P4 app/に除外物が混入" || ok "P4 除外 (キャッシュ/tests/relay無し)"
# (b) コピー先起動＝自己完結証明（:4797・応答者が本当にこのプロセスであることも確認）
OFFICE_HOME="$DHOME" OFFICE_DATA="$DTMP/data" python3 "$DTMP/app/server/office_server.py" --port $TPORT >/dev/null 2>&1 &
DPID=$!
sleep 1.2
kill -0 $DPID 2>/dev/null || ng "P4 コピー先サーバー即死 (${TPORT}先客/EADDRINUSE?)"
D_API=$(curl -s -H "X-Office-Local: 1" http://127.0.0.1:$TPORT/api/office)
echo "$D_API" | grep -q '"employees"' && ok "P4 コピー先サーバー起動+API応答" || ng "P4 コピー先起動失敗: $(echo "$D_API" | head -c 120)"
kill $DPID 2>/dev/null; wait $DPID 2>/dev/null; DPID=""
# (d) plist 妥当性（lint+中身+実行子の存在）
bash macapp/install.sh --print-plist > "$DTMP/p.plist"
plutil -lint "$DTMP/p.plist" >/dev/null && ok "P4 plist lint合格" || ng "P4 plist lint失敗"
grep -q -- "--port" "$DTMP/p.plist" && grep -q "4780" "$DTMP/p.plist" && grep -q "OFFICE_DATA" "$DTMP/p.plist" \
  && grep -q "SuccessfulExit" "$DTMP/p.plist" && grep -q "PYTHONUNBUFFERED" "$DTMP/p.plist" \
  && ok "P4 plist 内容 (port/OFFICE_DATA/KeepAlive/unbuffered)" || ng "P4 plist 内容不備"
PYARG=$(python3 -c "import plistlib,sys; print(plistlib.load(open('$DTMP/p.plist','rb'))['ProgramArguments'][0])")
[ -x "$PYARG" ] && ok "P4 plist の python3 実行可能 ($PYARG)" || ng "P4 plist の python3 不在: $PYARG"
# P4.5: relay 常駐 plist（--port無し・relay_agent.py・PathStateでconfig在時のみ起動・TCC回避）
bash macapp/install.sh --print-relay-plist > "$DTMP/rp.plist"
plutil -lint "$DTMP/rp.plist" >/dev/null \
  && grep -q "server/relay_agent.py" "$DTMP/rp.plist" && ! grep -q -- "--port" "$DTMP/rp.plist" \
  && grep -q "PathState" "$DTMP/rp.plist" && grep -q "office_relay.json" "$DTMP/rp.plist" \
  && grep -q "com.senao.aioffice.relay" "$DTMP/rp.plist" && ! grep -q "/Downloads/" "$DTMP/rp.plist" \
  && ok "P4.5 relay plist (relay_agent/PathState/no-port/TCC回避)" || ng "P4.5 relay plist 不備"
[ -f "$DTMP/com.senao.aioffice.relay.plist" ] && ok "P4.5 relay plist もTESTMODE deployで生成" || ng "P4.5 relay plist未生成"
# R120: 2 本とも ProcessType=Interactive（未指定は launchd が CPU と I/O を絞る＝重い作業と重なると走査が 10〜180 秒止まった）
python3 -c "import plistlib,sys; sys.exit(0 if all(plistlib.load(open(p,'rb')).get('ProcessType') == 'Interactive' for p in sys.argv[1:]) else 1)" \
  "$DTMP/p.plist" "$DTMP/rp.plist" "$DTMP/com.senao.aioffice.plist" "$DTMP/com.senao.aioffice.relay.plist" \
  && ok "R120 plist 2 本とも ProcessType=Interactive（launchd の CPU/I/O の絞りを受けない）" \
  || ng "R120 plist の ProcessType が Interactive でない（launchd が daemon の CPU と I/O を絞る）"
# TESTMODE deploy が書いた plist（$DTMP/app を指す）で target 実在を確認（rp.plistは実インストール先パス）
RTARGET=$(python3 -c "import plistlib; print(plistlib.load(open('$DTMP/com.senao.aioffice.relay.plist','rb'))['ProgramArguments'][1])" 2>/dev/null)
[ -f "$RTARGET" ] && ok "P4.5 relay plist target実在 (deployのrelay_agent.py)" || ng "P4.5 relay plist target欠落: $RTARGET"
# (e) TCC主張の機械固定: plist にも 既定DEST にも Downloads を書かない
grep -q "/Downloads/" "$DTMP/p.plist" && ng "P4 plist がDownloads参照 (TCC違反)" || ok "P4 plist にDownloads無し (TCC回避)"
grep -q 'Application Support/AIOffice' macapp/aioffice.env.sh && ok "P4 既定DEST=Application Support" || ng "P4 既定DEST不正"
# (f) 冪等＆非破壊: 2回目installで plist不変・data直下の追加物/config追記が残る・トップレベルstaleは剪定
touch "$DTMP/data/zzz_keep.marker"
python3 - "$DTMP/data/office_config.json" <<'EOF'
import json, sys
p = sys.argv[1]
cfg = json.load(open(p))
cfg["projects"]["P4マーカー部署"] = {"name": "P4マーカー"}
json.dump(cfg, open(p, "w"), ensure_ascii=False)
EOF
touch "$DTMP/app/stale_top.sh"
cp "$DTMP/com.senao.aioffice.plist" "$DTMP/p1.plist"
AIOFFICE_DEST="$DTMP" bash macapp/install.sh >/dev/null 2>&1 || ng "P4 install(2回目) exit≠0"
diff -q "$DTMP/p1.plist" "$DTMP/com.senao.aioffice.plist" >/dev/null && [ -f "$DTMP/data/zzz_keep.marker" ] \
  && grep -q "P4マーカー部署" "$DTMP/data/office_config.json" && [ ! -e "$DTMP/app/stale_top.sh" ] \
  && ok "P4 冪等+非破壊 (plist不変・data温存・staleトップレベル剪定)" || ng "P4 再installで破壊/剪定漏れ/plist差分"
# (g) uninstall TESTMODE: app削除・data温存・実plist/実SwiftBarに非接触（テスト後片付けが安全）
AIOFFICE_DEST="$DTMP" bash macapp/uninstall.sh >/dev/null 2>&1 \
  && [ ! -d "$DTMP/app" ] && [ -f "$DTMP/data/office_config.json" ] \
  && [ ! -f "$DTMP/com.senao.aioffice.plist" ] && [ ! -f "$DTMP/com.senao.aioffice.relay.plist" ] \
  && ok "P4 uninstall TESTMODE (app削除・data温存・両plist削除)" || ng "P4 uninstall 動作不正"
# (h) SwiftBar プラグイン構文
bash -n macapp/swiftbar/aioffice.5s.sh && [ -x macapp/swiftbar/aioffice.5s.sh ] \
  && ok "P4 SwiftBarプラグイン (構文+実行ビット)" || ng "P4 SwiftBarプラグイン不備"
rm -rf "$DTMP" "$DHOME"; DTMP=""; DHOME=""
fi
echo "  ℹ 本checkが保証しないもの: 実launchctl load/ログイン自動起動/KeepAlive実挙動/"
echo "    Automation TCC同意/再起動後の復帰。これらは macapp/install.sh 末尾のユーザー手順で確認する"

sec "11"
echo "▶ 11 MCPサーバー stdioスモーク (mcp_office.py)"
MHOME=$(python3 tests/make_home.py)
MOUT=$(printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"verify","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"office_instruct","arguments":{"session":"sess-verify0001","text":"verify経由"}}}' \
  | OFFICE_HOME="$MHOME" OFFICE_CONFIG="$MHOME/office_config.json" OFFICE_DATA="$MHOME" \
    python3 server/mcp_office.py 2>/dev/null)
MRC=$?
# stdout純度: 将来 office_server の import〜office_json/post_instruction 経路に print が混入した瞬間 fail する番人
echo "$MOUT" | python3 -c 'import sys,json; [json.loads(l) for l in sys.stdin if l.strip()]' 2>/dev/null \
  && ok "MCP stdout純度 (全行が正JSON)" || ng "MCP stdoutにJSON以外が混入"
# 応答数=id付き3リクエスト（通知は無応答）＝空出力の空虚green・過剰応答の両退行を検知
[ "$(printf '%s\n' "$MOUT" | grep -c '"jsonrpc"')" = "3" ] \
  && ok "MCP応答数 (3リクエスト=3応答・通知は無応答)" || ng "MCP応答数が3でない"
[ -f "$MHOME/.claude/office_inbox/sess-verify0001.json" ] && ok "MCP経由の投函 (在席セッションへinbox生成)" || ng "MCP投函失敗"
[ "$MRC" = "0" ] && ok "MCP EOF正常終了 (exit 0)" || ng "MCP exit=$MRC"
# R126 出勤の口（mcp_office.py --bot <id>）: 道具は口の 5 つだけ・出勤が口の状態に落ちる・いつもの道具（office_status）は呼べない。
# 続けて「終わりの形」= テスト用ポートの /api/office に Bot が 1 人。R127（不変条件 8 の改定）から中継へ送る形（relay_agent の伏字）にも
# Bot の行が載る＝Bot だけの狭い allowlist（本文とパスの鍵・feed は鍵ごと無い・verb は縮約）・sources.door は載らない。
# 相談の往復（ask → Mac の /api/approval/reply・スマホの id8 → office_inbox → ack）は tests/test_door_e2e.py（▶4 の unittest）。
OFFICE_HOME="$MHOME" python3 server/office_door.py add verifybot --name 検証の見回り >/dev/null 2>&1 \
  || ng "出勤の口: Bot を登録できない（python3 server/office_door.py add）"
MBOT=$(printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"verify","version":"0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"office_checkin","arguments":{"doing":"verify の見回り"}}}' \
  '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"office_status","arguments":{}}}' \
  | OFFICE_HOME="$MHOME" OFFICE_CONFIG="$MHOME/office_config.json" OFFICE_DATA="$MHOME" \
    python3 server/mcp_office.py --bot verifybot 2>/dev/null)
printf '%s\n' "$MBOT" | python3 -c '
import json, sys
r = {x["id"]: x for x in (json.loads(l) for l in sys.stdin if l.strip())}
names = [t["name"] for t in r[2]["result"]["tools"]]
assert names == ["office_checkin", "office_report", "office_ask", "office_inbox", "office_withdraw"], names
assert r[3]["result"]["isError"] is False, r[3]
assert r[4]["error"]["code"] == -32602, r[4]' 2>/dev/null \
  && ok "MCP --bot: 道具は出勤の口の 5 つだけ・出勤できる・office_status は呼べない" \
  || ng "MCP --bot: 道具が 5 つでない／出勤できない／セッションの道具が呼べた"
if lsof -ti tcp:$TPORT -sTCP:LISTEN >/dev/null 2>&1; then
  ng "出勤の口: :$TPORT に先客（孤児サーバー）が居る — 嘘 green を避けて中断"
else
  OFFICE_HOME="$MHOME" OFFICE_CONFIG="$MHOME/office_config.json" OFFICE_DATA="$MHOME" \
    python3 server/office_server.py --port $TPORT >/dev/null 2>&1 &
  SPID=$!
  D_OFFICE=""
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
    sleep 0.4
    D_OFFICE=$(curl -s -H "X-Office-Local: 1" "http://127.0.0.1:$TPORT/api/office" 2>/dev/null)
    case "$D_OFFICE" in *'"employees"'*) break ;; esac
  done
  kill $SPID 2>/dev/null; wait $SPID 2>/dev/null; SPID=""
  printf '%s' "$D_OFFICE" | OFFICE_HOME="$MHOME" python3 -c '
import json, sys
sys.path.insert(0, "server")
d = json.load(sys.stdin)
bots = [e for e in d["employees"] if e.get("vendor") == "bot"]
assert [e["session"] for e in bots] == ["bot-verifybot"], bots
assert bots[0]["verb"] == "verify の見回り" and bots[0]["listening"] is True and "external" not in bots[0]
assert d["sources"]["door"] == {"ok": True, "bots": 1, "n": 1, "asks": 0}, d["sources"]["door"]
import relay_agent
out = relay_agent._redact_office_for_relay(d)
rb = [e for e in out["employees"] if e.get("vendor") == "bot"]
assert [e["session"] for e in rb] == ["bot-verifybot"], rb
assert set(rb[0]) <= set(relay_agent._ALLOW_DOOR_ENTRY), sorted(rb[0])
assert not set(rb[0]) & {"cwd", "branch", "lastSaid", "lastOrder", "target", "feed", "sessions", "title"}, sorted(rb[0])
assert rb[0]["verb"] == "verify の見回り" and rb[0]["disp"] == "検証の見回り", rb[0]
assert "door" not in out["sources"], out["sources"]' 2>/dev/null \
    && ok "出勤の口: /api/office（:${TPORT}）に bot-verifybot が 1 人・中継へ送る形は Bot の表の鍵だけ（本文・パスの鍵なし・sources.door なし）" \
    || ng "出勤の口: /api/office に Bot が出ない／中継へ送る形の Bot の行が Bot の表を外れた"
fi
rm -rf "$MHOME"; MHOME=""
# 登録は常駐デプロイ済みなら app/ 側を推奨（コード更新は install.sh 再実行で反映）・未導入なら repo 正本
MCP_REG="$(pwd)/server/mcp_office.py"
[ -f "$HOME/Library/Application Support/AIOffice/app/server/mcp_office.py" ] \
  && MCP_REG="$HOME/Library/Application Support/AIOffice/app/server/mcp_office.py"
echo "  ℹ 実Claude Code登録: claude mcp add --scope user aioffice -- \$(python3 -c 'import sys;print(sys.executable)') \"$MCP_REG\""

sec "12"
echo "▶ 12 封書(dialog_seal)の土台 — CommonCrypto AES-256-GCM"
# R87-H0: server/ は標準ライブラリのみという不変条件を守るため、暗号は ctypes で
# macOS の CommonCrypto を叩く。check_stdlib.py は import 名しか見ないので
# **この OS 依存を見張れない**（vendored segno と同じ位置づけ）。ここで機械が確かめる。
python3 tools/check_cc_gcm.py > /tmp/ccgcm.txt 2>&1
CCRC=$?
# ★終了コードで分ける。全部を警告にすると **KAT 不一致でも verify が合格する**
#   （Astra レビューが実際にメモリ内でKATを1文字変えて再現した）。
#   2 = この Mac に無い（機能を出さないのが正しい）／1 = 検算に失敗＝止める
if [ "$CCRC" = "1" ]; then
  ng "封書の検算に失敗: $(tail -3 /tmp/ccgcm.txt | head -1)"
elif [ "$CCRC" = "0" ]; then
  ok "$(tail -1 /tmp/ccgcm.txt | sed 's/^✓ //')"
  # 素の Mac（/usr/bin/python3 3.9.6）でも封緘が通ることを確かめる＝配布先で死なない
  if [ -x /usr/bin/python3 ]; then
    /usr/bin/python3 -m unittest tests.test_dialog_seal > /dev/null 2>&1 \
      && ok "封書: 素のMacのpython3（$(/usr/bin/python3 -V 2>&1 | cut -d' ' -f2)）でも通る" \
      || ng "封書: /usr/bin/python3 で落ちる（配布先で機能が死ぬ）"
  fi
else
  # 使えない Mac は「会話ビューアを出さない」が正しい姿＝ここだけ警告に留める
  echo "  ℹ 封緘バックエンドが無い環境: $(tail -2 /tmp/ccgcm.txt | head -1)"
  echo "  ℹ この Mac では会話ビューア(caps.dialog)を出さない。平文フォールバックは実装しない"
fi
rm -f /tmp/ccgcm.txt

vt_end
echo
[ "${EVIDENCE_WARN:-0}" = "1" ] && echo "⚠ 本番の hook: 証拠列の分類（git:commit／test）が直近 24 時間 0 件＝台帳の証拠列が黙って空（▶8 を見る）"
if [ $NG -eq 0 ]; then
  if [ "${UI_SKIPPED:-}" = "1" ]; then echo "⚠ verify: 合格（ただし UI スモークは Playwright なしで省略＝見た目の回帰は未検査。verify.local を置くか VENV_PY を渡す）"; else echo "✅ verify: 全チェック合格"; fi
else echo "❌ verify: ${NG}件失敗"; exit 1; fi
