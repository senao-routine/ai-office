# ボス（R143）— 契約の正本

ボス＝本人の分身のエージェント。最初の役は**報告係**（セッションの様子と、終わった人・止まった人・待っている人をまとめて知らせる）。
この文書が口・形・ファイル・門の正本。掟の要点と変異の表は `.claude/rules/boss.md`、コードは `server/office_boss.py`。

いま入っている物（R143-S1a-2・S1a-3・S2a・S2b）: **AI なしの常時のまとめ**（`GET /api/boss/brief`）・数える口（`POST /api/boss/event`）・
設定（`POST /api/boss/config`）・枠の門 `gate()`（純関数）・**見回りの `tick`**（朝の時刻の自動算出・件数だけの朝の通知・夜の控えと朝の再現・
日報の冒頭の文＝下の 9 節）・門 G1／G2／G5／G6／G7／G8・**S2a の画面**（左の 1 行・報告パネル・入口・`GET /api/boss/report`＝AI なしの提案の回収・
`officectl.sh boss`＝下の 10 節）・**S2b の AI なしの下書き**（「あなたの番」の下の別枠・`GET /api/boss/drafts`・`drafts_state.json`・
入れる／コピー／見送る・数える配線＝下の 11 節）。
まだ無い物: AI と実行器（S3）・AI の下書き（S3c）／夕（19:30）の回（S4・今は `schedule.pm` に出すだけ）。`ai.enabled` はいつも偽。

## 1. 守る線

- **ボスの出力から指示の投函・許可へ、人の操作なしに届く道は 1 本も無い**。ボスのコードは送る・許す・雇う・端末を開く・答える関数を持たない
  （受け取る持ち物が閉じた集合・import と名前を AST で縛る・呼び元の集合を等号で固定する＝門 G1・G2・G7）。
- **本文を取り出さない**。名簿は数えるのに要る鍵だけを写して渡す（問いは有無だけ）・「終わった」は会話ファイルの印の有無だけを見る。
  まとめに入るのは表示名（24 字まで）・会話の id の先頭 8 字・12 桁のプロジェクトの印・数と固定の語だけ。
  ボスのファイルに会話の印を書くのは夜の控え（`stats.jsonl` の `night`）の **sid の SHA-1 の先頭 8 桁だけ**（sid の全体・頭・名前は書かない・
  14 日で削る・正本の 4 節 #22 の例外）。朝の時刻の材料は日ごとの最初の人の発話の**分だけ**（`state.json`）。
- **`office_json`・中継・MCP に載せない**。`relay_agent._ALLOW_TOP` は今の集合と等号で固定（`boss` を足すと赤）・`relay_agent`／`mcp_office`／
  `office_door` はボスを参照しない（門 G6）。ボスは Bot にしない・名簿に行を作らない。
- **`POST /api/seen` を押さない・`tasksDone` を使わない**（人の未読を消さない・常に 0 の数を使わない）。
- ログと例外の文は**固定の理由コードだけ**（`office_boss: <コード> <例外の種類>`・本文や JSON の断片を出さない・同じコードは 10 分に 1 回）。

## 2. 口

| 口 | 門 | 受ける物 | 返す物 |
|---|---|---|---|
| `GET /api/boss/brief` | loopback＋`X-Office-Local`（Origin があれば loopback） | なし（`?notify=1`＝押すとボスが開く頁＝取りに来た時刻を覚え、待っている知らせを `notice` で付ける・9 節） | 下の形（200）。`OFFICE_BOSS=0`＝`{v, ok:false, disabled:true, why:"env-off"}`・設定 `boss.enabled:false`＝`why:"off"`・まだ作れていない＝`{v, ok:false, why:"warming"}`（最初の作り直しが失敗したまま＝`"error"`） |
| `GET /api/boss/report`（R143-S2a） | brief と同じ | なし | まとめ（brief と同じ形）＋`proposals`＝`{会話の id の頭（8 字）: [{text, rec}]}`（返事の提案・下の 10 節）。まとめが使えなければ brief と同じ答え |
| `GET /api/boss/drafts`（R143-S2b） | brief と同じ | なし | `{v, ok, at, on, drafts:[{id, session, sidHead, name, text, finishedAt, inRoster, listening, state}]}`（AI なしの下書き・最大 5 本・下の 11 節）。`session` は宛先の会話の id の全体＝この口だけ（brief と report は頭 8 字のまま）。`on`＝設定 `report.drafts` の今の値（⚙ が読む・まとめが使えない答えにも付ける・読めない設定と `OFFICE_BOSS=0` では無い）。まとめが使えなければ brief と同じ答え（＋`on`） |
| `POST /api/boss/event` | **Origin 必須**（`_STRICT_POST` の `/api/boss/`）＋loopback | 事象の表の物だけ（下）・ほかの鍵が 1 つでもあれば 400 | `{ok:true}`／400（`unknown event`・`unknown keys`・`bad value`・`could not record`）／429（60 秒に 30 件を超えた） |
| `POST /api/boss/notice`（12/01） | **Origin 必須**＋loopback | `{id}` だけ（`<日>-am`・`<日>-ring` の形＝`NOTICE_ID`・ほかの鍵・形は 400） | `{ok:true, show}`（`show:true`＝引き取れた＝頁が通知に出す・ほかは `false`）／400（`bad value`）／429。下の 9 節 |
| `POST /api/boss/config` | **Origin 必須**＋loopback | 設定の表の物だけ（下）・`ai:true`・`allowCredits:true` は断る（同意の仕組みは後の段） | `{ok:true, boss:<効く形>}`／400（`unknown keys`・`bad value`・`consent-required`・`could not save`） |

`/api/boss/` の下の POST は**全部** Origin 必須（前方一致 1 本＝後の段が足す路も黙って開かない）。どの口も**自由文を受けない**（真偽・表の語・時刻 `HH:MM`・
選択肢の数だけ）・投函へ回さない。Origin なしの拒否は数だけ数える（`state.json` の `strictDenied`・下の 5 節）。

### 事象の表（`POST /api/boss/event`）

| `ev` | 欄 | 値 |
|---|---|---|
| `open` | `via` | `row`・`robot`・`hash`・`key`・`notify`・`cli` |
| `draft-open`・`draft-copy`・`draft-dismiss`（R143-S2b） | `id` | 下書きの id（`d_`＋16 桁の 16 進） |
| `draft-sent`（R143-S2b） | `id`・`edited`・`ratio`・`secs` | id／直したか（真偽）／送った字数 ÷ 入れた字数（0〜10 の数）／入れてから送るまでの秒（0〜7 日の整数） |

欄は全部要る（足りない・余計な欄は 400＝本文・宛先は受けない）。書くのは `{v, ts, ev, <欄>}` の 1 行だけ（本文・会話の id は書かない・
下書きの事象は `id` も書かない＝id の状態は `drafts_state.json`・下の 11 節）。後の段は行を足す。S2a の画面が送るのは開いた回の
`row`（左の行）・`robot`（部屋のボスのロボ）・`hash`（`#boss`）・`notify`（通知から開くリンク `#boss=notify`）・`key`（キー `b`）だけ
（閉じた回・固定時刻とデモの頁は送らない）。`cli` は表に残す（`officectl.sh boss` は数える口を叩かない＝下の 10 節）。

### 設定の表（`office_config.json` の `boss` の鍵・`POST /api/boss/config`）

| 鍵 | 値 | 既定 | 今の扱い |
|---|---|---|---|
| `enabled` | 真偽 | `true` | 偽で口が `disabled`（`why:"off"`）。画面から戻せる（config の口は動く） |
| `ai`・`allowCredits` | 真偽 | `false` | 偽だけ受ける（真は `consent-required`）。効く形はいつも偽 |
| `skipAbovePct` | `70`・`80`・`90`（整数） | `80` | 枠の門の自動の回の線 |
| `schedule` | `{am: "auto" か HH:MM, pm: HH:MM}`（一部だけでよい） | `{am:"auto", pm:"19:30"}` | S1a-3 が使う |
| `report` | `{proposals, drafts, watch}` の真偽（一部だけでよい） | 全部 `true` | `proposals`＝S2a の提案・`drafts`＝S2b の下書き（明るい画面の ⚙「ボスの下書きを出す」が `{report: {drafts}}` だけを書く＝11 節）・`watch` は後の段 |
| `bossVersionStrict` | 真偽 | `false` | S3 が使う |

書き込みは `office_config.json` の `boss` の鍵だけ（ロックの中で読み直して重ねる・入れ子は 1 段だけ重ねる・知らない鍵は残す）。

## 3. 常時のまとめの形（`GET /api/boss/brief`・8KB 以下）

```
{ v:1, ok:true, at:<作った時刻 epoch 秒>, lang:"ja"|"en",
  counts:{ waiting, stopped, working, finished, failed, noProof, noProofEarlier, proof, newFinished },
  waiting:[≤5 {name, kind, waitSec, sidHead, projectId}],
  stopped:[≤5 {name, k, agoSec, sidHead, projectId}],
  finished:{ ok, why, failed:[≤5], noProof:[≤5], proof:[≤5], more },
  quota:{ claude:{pct, resetsAt, stale}|null, codex:{pct, resetsAt, stale}|null },
  schedule:{ am:"HH:MM", amFrom:"auto"|"default"|"setting", amWhy:<理由の 1 行>, days:<数えた日数>, median:"HH:MM"|null, pm:"HH:MM" },
  ai:{enabled:false, available:false, reason, running:false, last:null},
  prose:[≤3 文] }
```

- **待っている（`waiting`）**＝「あなたの番」と同じ集合: 名簿の行（`roster` があれば `roster`・無ければ `employees`）のうち
  `attention` が真（真偽が無ければ許可待ちの分か問いの有無）。種類 `kind` は `plan`／`perm`／`question`／`stuck`（`ui/core/kind.js` の `attnKind`）・
  待ちの秒は `waitSeconds` と同じ順・並びは `attentionQueue` と同じ（15 分を超えた許可待ち → 問い → ほか・許可待ちの分の長い順・名前の順）。
  画面の左の行には出さない数（直下の「あなたの番」が持つ）＝文とテストの突き合わせにだけ使う。
- **止まった（`stopped`）**＝あなたの番でない行のうち、止まった理由（`err.k` が `api`・`limit`・`ctx`・作業中でない）がある行。新しい順。
  「止まっている?」（掲示なしの許可待ち）は番の側に入るので数えない。名簿の外（3 時間の窓の外）の `StopFailure` は S1a-3 が足す。
- **作業中（`working`）**＝あなたの番でない行のうち `state` が `working`。
- **終わった（`finished`）**＝返事待ち（正本 `office_timeline.finished_json`・対話の Claude・最後の決め手が `Stop`・90 秒静か・人が動かした会話・
  名簿に居る人は名簿の状態が正）。読めないときは空と区別する: `finished.ok=false`・`why`＝`no-hook`／`timeline-off`／`db-busy`／`error`・
  数は `null`（画面は「終わった —」）。候補が多すぎるときは `ok=true` のまま `why="capped"`。
- **証拠の 3 クラス**（並びの順）: `failed`＝24 時間の最後の証拠が失敗（行の証拠の札と同じ値）→ `noProof`＝**最後のターンの中に**証拠が無い
  （読めないも含む＝確かめる対象・悪いことではない）→ `proof`＝最後のターンの中に commit／テストの記録がある。
  `noProofEarlier`＝`noProof` のうち 24 時間以内の前のターンには証拠がある数。各項目は `evidence`（24 時間の最後の証拠 `{kind, ago}`・行の札と同じ）と
  `evidenceInTurn`（真偽・読めなければ `null`）を持つ。`more`＝一覧から外れた数の合計。
- **最後のターン**（`finished_json` の `evidenceInTurn`・`office_timeline._FIN_TURN`）: 頭は「最後の `UserPromptSubmit`」と「このターンを閉じた `Stop` より前の、
  閉じる事象（`Stop`・`StopFailure`・`SessionEnd`・`SessionStart`）」の新しい方（受信待機の配達で続けたターンは `UserPromptSubmit` を出さない）。
  頭より後・24 時間の窓に `PostToolUse`／`PostToolUseFailure` の `git:commit`／`test` があるか。問い合わせは人ごとに 1 本・取り出す行は 1 行まで。
- **枠（`quota`）**: Claude の週は名簿の JSON の `res.sevenDay`（`resetsAt` は今は `null`）・Codex の週は rollout の値（下の 4 節の選び方）。
  `pct` は画面の `usageRows` と同じ丸め（80・100 の境目を丸めで越えない）・`stale` は 15 分より古い。
- **`newFinished`**＝前回の報告（朝の通知の回＝`state.json` の `lastReportAt`・鳴らさなかった朝も含む）のあとに終わった数。まだ報告が無ければ `null`（文にも出さない）。
- **`schedule`**＝朝夕の時刻（下の 9 節の `morning_schedule`・`state.json` の日ごとの最初の発話と設定から・作るだけでは何も書かない）。
- **文（`prose`）**: 画面・朝の通知・日報が同じ文を使う（数が食い違わない）。数と固定の語だけ（名前・本文は入れない）。
  ①終わった（証拠の 3 クラス・前のターンの数）②止まった（0 なら無し・理由ごとの数）③あなたの番（＋Claude の週が 80% 以上なら 1 文）。
- **作り直し**: まとめは裏の 1 本のスレッドで作り、口は最後の値を即返す（会話ファイルの印の走査〔初回は 1 本あたり最大 128MB〕を要求のスレッドで回さない）。
  30 秒（`BRIEF_TTL`）より新しければ作り直さない・作りかけの間に 2 本目を起こさない・設定を書いた後は失効（作りかけの結果は捨てる）。
  材料（名簿・返事待ち・枠・言語・設定）のどれかが読めなくても残りで作る（読めない所は `null`）。

## 4. 枠の門 `gate(trigger, gauge, now, *, skip_pct=80, allow_credits=False)`（純関数）

見るのは **Codex の週だけ**（実行器の枠）。`gauge` は `status_board.collect_codex` の行。週の窓の選び方は画面の `usageRows` と同じ:
行そのもの → `secondary` の順に、`windowMinutes` が 10080 で `usedPercent` が有限の物（5 時間の窓が primary の人で 5 時間を週と読まない）。
戻る時刻を過ぎていれば 0%（窓が戻った）。古い値（6 時間より前の rollout＝`status:"stale"`）は最後の値をそのまま下限として使う。

| 使った % | 自動の回（`auto`） | 押したとき（`press`） |
|---|---|---|
| `skip_pct` 未満（既定 80） | 走る | 走る |
| `skip_pct` 以上 95 未満 | 見送る（`quota-high`） | 走る |
| 95 以上 100 未満 | 見送る（`quota-high`） | 確認 1 回（`quota-high`） |
| 100 以上 | 見送る（`quota-full`） | 断る（`quota-full`）・`allow_credits` が真なら確認 1 回 |
| 読めない（行が無い・10080 の窓が無い・値が欠け） | 見送る（`quota-unknown`＝失敗側に倒す） | 確認 1 回（`quota-unknown`） |

返す `{go: run|skip|confirm|refuse, why, pct, resetsAt}`。試験は 79・80・94・95・99・100・読めない・古い・窓の選び方の表（`tests/test_boss_core.py`）。
S1a-2 では呼び手が無い（AI が無い）。Codex を実際に起こす確かめと実行器（S3）は走る前にこの門を通す。

## 5. ファイル（全部ファイル＝不変条件 9）

`~/.claude/office_boss/`（フォルダ 0700・ファイル 0600・リンクのフォルダは使わない）。書き手は `office_boss._atomic_write` の 1 本
（同じフォルダの一時ファイル → rename・リンクを辿らない）・読み手は通常のファイルだけ（リンクと FIFO は開かない・1MB まで）・
読む → 変える → 置き換えるはファイルごとの `file_flock` の中。**まとめを作るだけでは何も書かない**。

| ファイル | 中身 | 保持 |
|---|---|---|
| `stats.jsonl` | 画面の事象 `{v, ts, ev, via}`・夜の控え `{v, ts, ev:"night", slot:"n22"|"n02", n, ids:[sid の SHA-1 の先頭 8 桁]}`・朝の再現 `{v, ts, ev:"replay", slot, at, ok, why, n, eligible, reproduced, changed, notHuman, unknown, ratio}`・鳴らし直し `{v, ts, ev:"ring", res}`（9 節・M1 の後）・知らせの届け先 `{v, ts, ev:"notice", res:"page"|"mac"|"notify-error"|"opened"|"replaced"}`（9 節・12/01） の 1 行ずつ（数と短い印だけ） | 14 日より古い行と 256KB を超えた古い行を書くたびに落とす |
| `state.json` | `{v, strictDenied:{boss, other}, firstSpeech:{at, days:{"YYYY-MM-DD": 分}}, slots:{"<日>-am"|"<日>-n22"|"<日>-n02"|"<日>-ring": 結果}, lastReportAt, replayedUpTo}`＝拒否の回数・日ごとの最初の人の発話（14 日まで・分だけ）・済みの印（`sent`／`quiet`／`silent`／`error`／`notify-error`〔通知の口が落ちた朝＝同じ朝に出し直さない〕／`ok`…・新しい方から 40 個）・前回の報告の時刻・数え終えた夜の控えの時刻。知らない鍵は残す | 消さない（slots は 40 個・firstSpeech は 14 日） |
| `drafts_state.json`（R143-S2b） | `{v, drafts:{"d_<16 桁>": {state, at, n?, sha?}}}`＝下書きに人がした事（`opened`・`copied`・`sent`・`dismissed`）と時刻・字数・文の sha（会話の id と文の SHA-1 の先頭 16 桁）だけ（文・宛先は書かない）。読み込みは表の鍵だけ（未知の鍵は捨てる＝「自動で送る」を表す鍵は無い） | 24 時間より古い行は読むときも書くときも捨てる・200 行まで |

## 6. 止め方

- 環境 `OFFICE_BOSS=0`＝ボス全体（口は `disabled`・まとめを作らない・数える口も書かない・**tick は何もしない**＝朝の通知・夜の控え・数え直しも無い・
  日報の冒頭の文も無い）。
- 環境 `OFFICE_BOSS_AI=0`＝AI だけ（今は `ai.reason:"env-off"` が出るだけ）。
- 設定 `boss.enabled:false`＝画面から（口は `disabled`・tick も何もしない・config の口だけは動く＝戻せる）。

## 7. 持ち物（`office_boss.attach(host)`）

閉じた集合 `HOST_KEYS`＝`now`・`lang`・`home`・`config`・`write_boss_config`（`boss` の鍵だけ）・`office`（名簿の写し）・`finished`・`codex_gauge`・
`notify`（R143-S1a-3・ローカルの通知を出す口 `notify(題, 本文, quiet=)`＝`office_server.notify_mac` の 1 つの引数・OFFICE_HOME の注入で偽の通知が無ければ鳴らさない）・
`session_meta`（R143-S1a-3・会話の記録と時間軸の**鍵と時刻だけ**: `("firstSpeech", now, 日数)`＝日ごとの最初の人の発話の分／`("replay", now, {at, ids, employees})`＝
夜の控えの再現の数。本文を返さない・ほかの名前は `ValueError`）・
`reply_tail`（R143-S2a・会話の id → 最後の text ブロック 1 つ（全体）か None＝`office_server._boss_reply_tail`＝`office_timeline.reply_tail`・
会話ファイルの**末尾 256KB だけ**を読む・読むだけ・拾うのはボスの側で末尾 1,500 字の中の行だけ＝下の 10 節）。`config` は実際に開いて決める＝
ファイルが無い（`FileNotFoundError`）ときだけ `{}`・読めない（権限・親のフォルダに入れない・入出力）・壊れている（JSON・根が辞書でない・UTF-8 でない）
ときは例外＝既定（除外なし）と区別する（R143-S2a・素の python3 3.9 でも同じ）。
`attach` は表とちょうど同じ鍵の dict だけを受ける（足りない・余計な鍵は `ValueError`）。設計の表の残り（`codex_bin`・`child_env`）は使う段が
足す（表の外へは設計の回で）。渡すのは daemon（`office_server._boss`・初めて口が使われたときに 1 回）＝import の時には何もしない（中継と MCP のプロセスでは
渡さない）。名簿の写し（`_boss_row`）の鍵: `session`・`vendor`・`state`・`kind`・`age`・`approvalMin`・`listening`・`projectId`・`title`・`disp`・`name`・`dept`・
`minionsLive`・`attention`・`question`（真偽）・`ask{tool,kind,min}`・`err{k,ago}`・R143-S1a-3 の `sid8`（`office_timeline.sid8`）・`rosterFinished`
（`office_timeline.roster_finished`＝名簿の側の返事待ち・定義し直さない）・`quiet`（消音の Bot＝`_quiet_sessions`）。

## 8. 門（`tests/test_boss_gate.py`・`tests/test_boss_core.py`・`tests/test_strict_post.py`）

| 門 | 確かめる物 |
|---|---|
| G1 | `HOST_KEYS` と `office_server._boss_host` の鍵が一致（設計の 13 個の部分集合）・持ち物から名前で辿れる関数の閉包に投函・許可・雇用・端末・回答の関数が無い（R143-S1a-3 の `notify`・`session_meta` から投函・許可・端末へ辿れるようにした写しは赤）・名簿の写しに本文の鍵が無い・`attach` は余計な持ち物を断る |
| G2 | `office_boss.py` の import は許可リストと等号（標準ライブラリ数個＋`office_common`・R143-S2b で `hashlib`＝下書きの id と文の sha の計算だけ）・`office_common` の名前は `file_flock` だけ・子を起こす口（`subprocess`・`os.system`・`os.posix_spawn` など）と名前で引く口（`getattr`・`sys.modules`・`__import__` など）が無い・書く／作る呼び出しは決まった関数の中だけ・投函と許可の置き場と口の文字列が無い・持ち物は表の鍵でだけ引く・import の時に何も作らない |
| G5（R143-S2b） | 下書きから投函へ人の操作なしに届く道が無い: ボスの画面（`ui/app/boss.js`・`ui/app/boss_drafts.js`・`ui/core/boss.js`）に投函・許可・雇用・送信を押す語（`postInstruct`・`/api/instruct`・`approvalReply`・`delivery`・`.send(`・`requestSubmit`・`submit`・`KeyboardEvent`…）が無い・下書きの画面が叩く口は `/api/boss/drafts` と `/api/boss/event` だけ・［入れる］は名簿の中の会話だけ（送信シート `ui/hud/sheet.js` は使わない＝本人の裁定 2026-11-26）・成功フック `boss.onSent` を呼ぶのは `ui/app/composer.js`（入力欄の submit が届いた後）の 1 か所だけ（`ui/core/boss.test.js` が字面で固定）・［入れる］で `/api/instruct` が 0 件・人の Enter でちょうど 1 件・押しっぱなしの Enter で 0 件（`tests/app_smoke.py` の boss の節） |
| G6 | `_ALLOW_TOP` は今の集合と等号・`boss` の鍵は中継に出ない・`relay_agent`／`mcp_office`／`office_door` はボスを参照しない・`office_json` に `boss` の鍵が無い |
| G7 | `post_instruction`（今は 5 か所）・`write_approval_reply`・`hire_session`・`answer_bot` の呼び元と、`relay_agent`・`mcp_office` が `office.<名前>` で参照する名前の集合を等号で固定（`office_door` は `office_server` を読まない） |
| G8 | `/api/boss/` の POST は Origin 必須（`tests/test_strict_post.py` の行）・GET（brief・report・drafts）は loopback＋`X-Office-Local`・自由文と表の外の鍵は 400（下書きの事象の本文・宛先も）・`ai:true` は断る・投函と許可の置き場は 1 バイトも変わらない（下書きの事象を受けても）・`OFFICE_BOSS=0` で口は `disabled`・本物の daemon（空きポート・一時 HOME）で 1 往復 |

変異（守りを 1 つずつ外すと赤）の表は `.claude/rules/boss.md`。

## 9. 見回りの tick と朝の通知（R143-S1a-3）

- **置き場**: `office_server._watch_once`（60 秒）の**最後**に `office_boss.tick(host, now_local)` を**独立の try/except** で呼ぶ（前に置くとボスの例外で ❗ の知らせ・
  日報が毎周飛ぶ）。ログは `⚠ watch_loop: boss-tick <例外の種類>` だけ。tick は**判断だけ**（時刻・止め方・済みの印）＝子を起こさない・AI を呼ばない・
  `OFFICE_BOSS=0`・`boss.enabled:false`・付いていない持ち物では何もしない。済みの印は `state.json` の `slots` とメモリ（常駐を作り直しても同じ回は 1 回）。
- **朝の時刻（`morning_schedule`・純関数）**: `boss.schedule.am` が `auto`（既定）なら、直近 14 日の「最初の人の発話」（会話の記録の user の行のうち `origin.kind=human`・
  サイドチェーンと isMeta を除く・日はローカル・今日は数えない）の中央値の 25 分前を 5 分刻みに切り下げ、04:30〜09:30 に丸める。5 日に満たなければ 07:00。
  `HH:MM` を設定すればそれ（`amFrom:"setting"`）。理由は 1 行（例「最初の発話の中央値 06:14 の 25 分前（14 日）」）を brief の `schedule.amWhy` に出す。夕は 19:30（設定）。
- **数え直し**: 毎週月曜の最初の巡回と、まだ無い・7 日より古いときに、裏の 1 本（`attach` の起こし方）で `session_meta("firstSpeech")` を読み、日ごとの分だけを
  `state.json` の `firstSpeech` へ（失敗の後は 1 時間あける）。**OFFICE_HOME の注入（試験・dev）で起こし方を差していなければ起こさない**。初めての数え直しの最中は
  朝の通知を既定の 07:00 で先走らせない（次の巡回で決める）。
- **朝の通知**: 窓 [朝の時刻, ＋4 時間) の最初の巡回で 1 回（Mac が眠っていれば起きた最初の巡回・窓を過ぎたらその朝は出さない）。文は件数だけ（`morning_text`・
  本文 90 字以内・数は `build_brief` の counts＝`prose` と同じ関数）: 「おはようございます — 終わった N 本（証拠なし N）・止まった N 本・あなたの番は N 件。
  AI オフィスの『ボス』を開く」（読めない数は「—」。末尾は `PANEL_READY`＝R143-S2a で画面が入ったので True。画面の無い版へ戻すときは False＝「AI オフィスを開く」＝まだ無い画面を通知で案内しない）。**何も無ければ鳴らさない**（終わった・止まった・あなたの番がどれも 0 か読めない＝`silent`）。
  **07:00 より前は音なし**（`notify(…, quiet=True)`）。消音の Bot（名簿の写しの `quiet`）の相談は数えない。鳴らしても鳴らさなくても `lastReportAt` を残す（`newFinished` の基準）。
  08:30 の朝のまとめ（`build_morning_report`＝`tasksDone` と `/api/seen` で毎朝鳴っていた）はこれに置き換えた（撤去）。
- **発話の時に 1 回の鳴らし直し（関所 M1 の後・本人 2026-11-29「発話の時に 1 回鳴らす」）**: M1（11/26〜28）は開いた日 0 で落ちた。朝の通知は 8 朝とも
  `quiet`（自動の時刻 05:30 が 07:00 より前＝音の鳴る朝が無い）だった。そこで、朝の通知が `quiet` だった日に限り、12:00（`RING_UNTIL`）までの毎周、
  ①報告の時刻の後に報告を開いた印（`stats.jsonl` の `ev=open`）があれば `opened` で終える ②無ければ `session_meta("humanSince")`
  （`office_timeline.human_since`＝報告の後の最初の人の発話の時刻・人の発話の決まりは最初の発話と同じ 1 本 `_human_ts`・前の照会の
  `RING_OVERLAP`＝2 分前より後に更新された記録の末尾 256KB だけ〔`_tail_lines`＝最後の返事の読み手と同じ 1 本〕）を引き、報告の時刻から今までの
  発話を見た周に 1 回だけ**音あり**で朝と同じ文（`morning_report`＝その時の数・何も無ければ `silent`）を出す。印は `slots` の `<日>-ring`
  （`sent`／`silent`／`opened`／`error`／`notify-error`・作り直しても同じ日は 1 回）と `stats.jsonl` の `{ev:"ring", res}` の 1 行（次の関所の材料）。照会できない周は `ring-wait`（照会の時刻を進めない＝次の周で同じ所から）。
  基準は今日の報告の時刻だけ（`lastReportAt` が今日の 0 時より前なら照会しない）・朝を出した周は照会しない・音の鳴った朝（`sent`）と沈黙の朝は照会もしない。
  読めない記録があった周は照会の時刻を進めない・鳴らす直前に開いたかを見直す・鳴らす前に印 `pending` を書く（鳴らした直後に常駐が落ちても同じ日に二度鳴らさない）。
  残る形（見直し 1 回目で受けた）: 基準の `lastReportAt` は朝の巡回の始めの時刻＝通知が出るまでの数秒の発話でも鳴る（その人は居る＝鳴ってよい）・`notify_mac` は osascript の失敗を返さない＝`sent` は「通知の口へ渡した」（朝の通知と同じ）。
  末尾より前に埋もれた発話（1 分の間に 256KB を超える出力が続いた時）は拾わない＝次の発話で鳴る。変異= `tests/mutations/r143_m1ring.json`（20 件）。
  **鳴らし直しの結果（11/30・12/01）**: 2 朝とも音つきで出た（`sent`）が開いた回 0＝測り直しも落ちる側。本人は「気づいたが開かなかった」・osascript の通知は押すと
  スクリプトエディタが開く（パネルへは文の案内だけ）→ 次の直し＝下の「押したら開く通知」。
- **押したら開く通知（本人 2026-12-01「押したら開く通知に替える」）**: 朝の通知と鳴らし直しは `_send` の 1 本で渡す。押すとボスが開く頁＝このブラウザの通知を
  許した明るい画面（`Notification.permission === "granted"`）は `GET /api/boss/brief?notify=1` で取り（見えていない間も＝30 秒ごと・ブラウザが絞れば 1 分）、
  サーバーはその時刻（`pageAt`）を覚える。知らせを渡す時に頁が `PAGE_FRESH`（150 秒）の内に来ていれば、知らせ（id＝済みの印の名前・題・本文・音なし）を
  メモリに置いて頁に渡す（Mac の通知は出さない）。頁は `POST /api/boss/notice {id}` で引き取れた（`show:true`）時だけ通知に出す
  （`new Notification(題, {body, tag, silent:音なし})`・押すと `window.focus()` と `openBoss("notify")`）。`NOTICE_WAIT`（150 秒）の内に引き取られなければ、
  次の巡回の最初（`_notice_due`）に Mac の通知へ戻す。引き取りと戻しは同じロックの中で取り外す＝同じ知らせを頁と Mac の両方で出さない・2 枚目の頁は出さない。
  頁が来ていなければ今まで通り Mac の通知（押しても開かない）。印（`slots` の `<日>-am`／`<日>-ring`）の意味は変えない（`sent`＝「通知の道へ渡した」）・
  数の記録 `{ev:"notice", res:"page"|"mac"|"notify-error"}`。見直し 1 回目（12/01・Astra・pass・medium 5／low 2 を全部直した）: 頁の鮮度と待つ時間は
  渡す瞬間の時計で計る（巡回の始めの時刻だと数えている間に来た頁を古いと見た）・引き取りと戻しの時に報告の時刻の後に開いたかを見直す（開いていれば
  出さない＝`res:"opened"`・読めなければ出す側）・引き取られていない朝の知らせを鳴らし直し（同じ文の音あり）が置き換えた回は `res:"replaced"`・
  まとめを作っている間（warming）に来た頁も覚える・画面は取り寄せの予約をいつも 1 本にする・開いたままのパネルへ通知から戻った回も `via:"notify"` で数える・
  見本の下書きは見えていなくても 1 回取る。許すのはパネルの［通知を許可する］だけ（人の操作の中で `requestPermission`・
  頁を開いただけでは聞かない）・止めた頁（`denied`）はパネルに 1 行だけ・固定時刻とデモの頁は通知を使わない（golden は変わらない）。
  残る形: `pageAt` と知らせはメモリだけ＝待っている間に常駐を作り直すとその知らせは出ない（配備の間の 2 分半）・ブラウザが頁を凍らせた・捨てた
  （メモリの節約）間は頁が来ない＝Mac の通知へ戻る・頁が引き取った後に OS が通知を出さなかった回は戻さない（Chrome の通知は Mac の設定で音つきで許可＝12/01 に確かめた）・
  11:59 に渡した鳴らし直しは最大 150 秒 12:00 を過ぎて出る。変異= `tests/mutations/r143_notice.json`（32 件）。
- **夜の控えと朝の再現（独立の正解）**: 22:00〜24:00・02:00〜04:00 の最初の巡回で 1 回、名簿（employees の写し）の返事待ち（`rosterFinished`・Claude の行）の
  `sid8` だけを `stats.jsonl` へ。朝の通知の回に、まだ数えていない 16 時間以内の控えごとに `session_meta("replay")`（`office_timeline.night_replay`）を呼び、
  「印が 1 つの会話に結び付き・控えの後に新しい事象（idle_prompt・hire を除く）が無く・人が動かした」会話（eligible）のうち、今の `finished_json`（名簿つき）が
  返事待ちに入れた数（reproduced）と割合（ratio）を 1 行ずつ書く。3 晩で 90% 以上が S2a へ進む前の関所（計画 §3.11）。
  関所を答える道具= `python3 tools/boss_stats.py --night-replay`（読むだけ・終了コード 0＝進む／1＝止まる／2＝データ不足）: `ok` の `replay` の行を晩ごと
  （控えの時刻から 6 時間引いた日付＝22 時と翌 2 時の控えが同じ晩）に足し、対象（eligible）が 1 以上あった晩を新しい方から 3 晩とって 再現／対象 を見る。
  対象 0 の晩・数えられなかった回（`ok:false`）は晩に数えない（数だけ出す）。出すのは数と日付だけ（会話の印は出さない）。回帰= `tests/test_boss_stats_night.py`。
- **日報（18 時）**: md の見出しの次にボスのまとめの文（`daily_prose`＝brief の `prose`）を足す（通知の本文は今までのまま）。
- 回帰= `tests/test_boss_core.py`（ScheduleTest・MorningTextTest・TickTest・RingTest・NoticeTest）・`tests/test_boss_gate.py`（`?notify=1` の旗だけが頁を覚える・
  引き取りの口は Origin 必須で id だけ）・`tests/app_smoke.py --only-boss`（許可のボタン・引き取れた知らせだけを出す・押すとパネル・止めた頁）・`tests/test_notify_report.py`（BossWatchTest＝最後の try・例外で止まらない・順・日報の文・
  `_watch_once` を通した朝）・`tests/test_office_timeline.py`（FirstSpeechTest・HumanSinceTest・NightReplayTest）・`tests/test_door_panel.py`（消音の Bot）。

## 10. 画面と AI なしの提案の回収（R143-S2a）

- **左の 1 行**（明るい画面・「あなたの番」の直上・`ui/app/boss.js`）: `ボス  止まった N · 終わった N  ●`。数は brief の `counts` を**そのまま**
  （画面で数え直さない・「待っている」は直下の「あなたの番」が持つので出さない）。0 は 0・止まったも終わったも 0 なら「いまは静かです」・終わったが読めなければ
  「終わった —」・止まったが読めなければ「止まった —」。未読の点（題材の緑 1 色）＝この端末で最後に開いたときのまとめの時刻（localStorage
  `aioffice.app.bossSeen`）より新しい「終わった／止まった」がある（サーバーの状態は増やさない・同じ端末の別のタブで開いたら `storage` の知らせで読み直す・
  保存する時刻は後ろへ戻さない）。**固定時刻（`?t=`）・デモ・API が引けない（warming・disabled・通信の失敗）ときは行を出さない**＝`app.png` は不変。
  固定時刻の頁でだけ `?boss=1`（行）・`?boss=open`（行とパネル）が見本になる（取り寄せは 1 回・数える口へ送らない・端末に書かない＝golden `app_boss` と
  スモークのロボの検査が使う）。
- **入口はどれも `openBoss()` の 1 本**: 行・部屋のボスのロボ（3D の主の部屋だけ・`scene.projectBoss()` から 52px＝`ui/iso` と同じ流儀・使えないときは
  人を選ぶ処理へ落ちる）・`#boss`（`hash`）・通知から開くリンク `#boss=notify`（`notify`・朝の通知は osascript で押しても画面を開けない＝文で案内し、
  リンクを開いた回だけを数える）・キー `b`（開閉・入力欄・検索・端末・モーダル／シートなどの覆う面・IME の変換中・押しっぱなしでは効かない）。
  `#boss` は開いたら URL から消す（同じリンクをもう一度押しても開く）・まとめが届く前なら届いたときに開く・固定時刻とデモでは開かない。
  **AI を走らせる口は `runBoss()` だけ**（［ボスに読ませる］＝`ai.enabled ∧ ai.available` のときだけ出る＝S2a のサーバーは出さない。S2a の `runBoss` は
  何も送らない＝S3c が `POST /api/boss/run` をこの中にだけ入れる）。呼び元は `ui/core/boss.test.js` が字面で固定する。
- **報告パネル**: 中央の列を覆う（会話の列＝見出し・会話・端末・入力欄は下に残して `inert`・下書きとスクロールは失わない）。開いている間だけ
  `document.documentElement.dataset.bossOpen = "1"`（R142 の数字・J／K はこの旗の間は何もしない）。開くときに、答えた後の自動移動の予約（R142 の
  「次の番へ」）を取り消し、自動移動は動かす瞬間にもこの旗を見て動かない（送信中に開いた回も・読んでいる裏で人を替えない）。開いたまま［大きく］の後に
  ロボを押したら、中央の列を見える形へ戻して［戻る］へ。パネルの上に「新しい会話」のメニューを開いたら、Esc はまずメニューを閉じる（次の Esc でパネル）。
  閉じる＝Esc・［戻る］・行・キー `b`・一覧・部屋・パネルで人を選ぶ（その人の会話へ）・左の「アプリの端末」の一覧と選び口から端末を前に出す。
  行ごとの押した先（名簿の会話）は描き直しの鍵に入れる（名簿が後から届いた・名簿から消えた、で押せる行が変わる＝`ui/core/boss.js` の `panelLinks`）。
  上から 文（`prose`）→ あなたの番（≤3＋ほか N・並びは `listGroups().turn` のまま＝画面の一覧と同じ人・同じ順。行の補足は**左の一覧と同じ行**
  ＝同じ画面の中だけ・中継にも外にも出ない）→ 止まった（≤3・数が読めない〔名簿が読めない＝`null`〕は「—」で、「止まった人はいません」は数が明示の 0 の
  ときだけ）→ 終わった（失敗 → 証拠なし → 証拠あり・各 ≤3＋「ほか N ▸」で 5 人まで・名簿の外の人は「一覧の外」）→ 枠（Claude 週・Codex 週）→
  朝の報告の時刻と理由。名前は 14 字で切る・パスとファイル名は出さない・**表示は textContent だけ**。押している間と同じ中身のときは描き直さない。
  開いている間は 30 秒ごとに `GET /api/boss/report` を取り直す（頁が見えていない間は待つだけ＝見えた後の回で取り直す）。**開き直したときと取り直しに
  失敗したときは前の回の報告（提案）を捨て、その回の答えが届くまで最新のまとめだけを出す**（閉じた後・開き直した後に届いた古い答えも使わない）。
- **返事の提案（AI なし・手元だけ・計画 §3.3(a2)）**: `GET /api/boss/report` が「終わった」の各行（まとめの一覧に出ている人・あなたの番でない・
  設定 `boss.exclude.projects` のフォルダでない）の最後の返事（持ち物 `reply_tail`）から**正規表現だけで**拾う（`office_boss.proposal_marks`）。
  除外は**フォルダの印**（`office_timeline.folder_id`＝cwd の NFC の SHA-1 の先頭 12 桁＝`record_states` の `cwdh`・avatarMode=project の projectId と
  同じ式）で比べる＝既定の avatarMode=session（projectId は会話ごと）でも、同じフォルダの会話はどれも読まない。会話のフォルダの印は**全部**持つ
  （`finished_json` の `folderIds`＝会話ファイルの最初の人の行の cwd・末尾 256KB の行の cwd〔途中で移った先・終わった時のフォルダ〕・名簿で見た
  cwd の印〔`sessions.cwdh`〕）＝**どれか 1 つでも除外に当たれば読まない**。**設定が読めない回（読めない・壊れた JSON）は除外の有無が分からない＝
  どの返事も読まない**（提案なしのまとめ・倒す側は読まない側）・除外があるのにフォルダの印が分からない会話も読まない。設定 `report.proposals:false`
  なら、メモリの値も返事の読み手も見ずに空の `proposals`（メモリの値は消す）。拾うのは返事の**末尾 1,500 字の中で始まる行**だけ（コードの囲みの
  内外は返事の全体で決めてから切る）:
  ①見出し＝行頭（空白・引用・# ・箇条書きの記号・番号・対になった太字・括弧を除いて）が「提案」「次の一手」「おすすめ」「推し」「Recommended」（と英語の
  Proposal(s)・Suggestion(s)・Next step(s)・Recommendation(s)）で始まり、語と、語に付いてよい物（番号「提案 1」・括弧の注「（推し順）」＝注は 80 字まで・
  中に「：」「＝」が入ってよい・つなぎ＋見出しの語「提案と次の一手」「Recommended next steps」・見出しの名詞「提案一覧」「おすすめ順」「おすすめの進め方」）
  だけの行か、その後にコロンが続く行。**ほかの字が残る行は短くても見出しにしない**（「提案どおり進めました」「提案の件」「提案 3 件を反映」）。
  語の直後が助詞（は・が・を）の行（「提案は 3 つです。…」「提案が 2 つ、…」
  「**提案**を …」）は、次の空でない行が箇条書きのときだけ見出し（コロンの後の文は無い）。「提案した」「提案する」のように語の直後が助詞でない文の行は
  見出しにしない。見出しの語で始まらなくても、飾りを除いて 24 字以内で文の終わりで閉じず、推しの語が括弧の注の中にだけある行（「次の提案（推しが先頭）」
  「次に効きそうなこと（推しを先頭に）」）は、次の空でない行が箇条書きのときだけ見出し（この行は推しの行として足さない）。コロンの後の文と直後の箇条書き
  （入れ子と続きの行は数えない＝入れ子の「次の一手:」からも新しいまとまりを作らない・見出しが箇条書きの 1 行ならその子だけ）を拾い、末尾に近い方から 3 本。
  ただし見出しの行のコロンの後の文が、最初の文の
  終わり（「。」まで、または行の終わりまで）で「ました」か「でした」で終わるとき（済んだことの報告「提案 2（…）: …に足しました。」）は、その文を提案に
  しない（切る前の文で判定する・文の終わりの括弧の注「…に足しました（理由 2 つ）。」は見ない）。その行の箇条書きの子も、同じ判定で済んだ報告なら拾わない。見出しだけの行（コロンの後が無い）と、ふつうの箇条書きの
  提案の行には、この判定を掛けない（過去形の判定を広く掛けない）
  ②推し＝行頭 24 字に「推し」「おすすめ」「推奨」「Recommended」（機械が付ける印・推しの印は箇条書きの行にもともと推しの語があるときだけ付ける・
  助詞の見出し「推しは…。」はその行の文も足す・注の中だけの推しの見出しと、拾わなかった済んだ報告は足さない）
  ③どれにも当たらない返事は**何も出さない**（末尾を代わりに見せない）。
  コードの囲みの中は読まない（引用の印 `>` を外してから見る・開く行＝` か ~ が 3 つ以上〔` の囲みは後ろの文に ` を含まない〕・閉じる行＝開いた字と同じ字で
  同じ数以上〔後ろは空白だけ〕か、囲みを開いた引用が終わった行）・太字は対になった Markdown の飾り（`**…**`・`__…__`）だけを外す（バッククォートの中は
  触らない・`__init__.py` のような識別子の `__`・英数字に挟まれた `**` は残す・中身が見出しの語の `__Suggestions__` は `**Suggestions**` と同じに外す）・
  表示の 1 行は空白だけを両端から外す（本文の頭の「-」「・」「:」は残す＝`--dry-run`・負の数。飾りは見出し・箇条書きの記号として認めた位置でだけ外す）・
  各行 40 字・1 人 3 行・制御文字は落とす。拾った行だけを 60 秒メモリに置き（鍵は (会話, ターンの印＝finishedAt)＝同じ返事に限って使い回す・過ぎた物は
  引かれなくても report のたびに消す）、**返事の文は持たない・
  どのファイルにも書かない・office_json・中継・MCP に載せない**（11-10 の「秘書は本文を読まない」の例外＝手元で読む・計画 §7 で本人に見せる）。
  グローバルの返事の決まりは変えない。
- **返事の読み手**（`office_timeline.last_reply_text`／`reply_tail`）: 会話ファイルの**末尾 256KB だけ**を読み、最後の assistant の text ブロック 1 つ
  （全体）を返す。後ろから見て、状態の行・サイドチェーン・`isMeta` の user・考えだけの行は飛ばし、道具の呼び出し（同じ行の中もブロックを末尾から見る＝
  `[text, tool_use]` は道具）・user の行（道具の結果・人の発話）・合成のエラー行が先に来たら None（最後の出力が返事の文でない）。途中から読んだ
  最初の 1 行は捨てる。FIFO とリンクは開かない・通常のファイルだけ・読むだけ。
  `tools/boss_stats.py --proposals`（A7）も同じ読み手と同じ拾い方で数える（件数と割合だけ・終了コード 0＝進む／1＝止まる／2＝データ不足／3＝判定できない
  ＝設定が読めない・合否は丸める前の件数と分母で決める・`--now` の時点の数えは更新が `--now` より後の会話を入れない）。画面と同じく、ボスに読ませない
  フォルダの会話は返事を読む前に外す（`office_timeline.transcript_folders`＝最初と末尾の cwd・数は `excluded`）。設定のファイルは daemon と同じ決まり
  （OFFICE_CONFIG → OFFICE_DATA → 常駐の置き場 → リポジトリの根・出力は `configFrom` の種類だけ）。
- **端末**: `server/officectl.sh boss`＝`GET /api/boss/brief` だけ（まだ作っている間は 1 秒おきに 5 回まで）を `office_boss.cli_lines` で 1 画面（24 行まで・
  文と名前の一覧だけ・返事の本文と提案は出さない）。数える口は叩かない（Origin の要る POST を端末から送らない）。
- **朝の通知**: `PANEL_READY` を True にした＝末尾が「AI オフィスの『ボス』を開く」。
- 回帰= `ui/core/boss.test.js`（純関数・入口と AI の口の呼び元・送らない語・旗・「終わった」は ja のボスの鍵だけ）・`tests/test_boss_report.py`（読み手・
  拾い方の合成の表 `tests/fixtures/boss/replies.json`・報告・本物の server・端末の 1 画面・A7 の道具）・`tests/app_smoke.py` の boss の節（`--only-boss`）・
  golden `app_boss.png`（固定の世界 `tests/fixtures/world/boss.json`＋`tests/fixtures/boss/boss.json` を `tools/ui_shot.py` の `boss_fixture` がサーバーの関数で組む）。
  変異の表= `tests/mutations/r143_s2a.json`。

## 11. AI なしの下書き（R143-S2b・計画 §3.7・§3.8・G5）

- **本人の裁定（2026-11-26・別モデルの見直しが 2 回とも fail で上限に達した後の作り変え）**:「入れるを絞る」＝［入れる］は**名簿の中の
  会話だけ**（その会話を選んで中央の入力欄に置くだけ）・名簿の外の会話の下書きは［コピー］［見送る］だけ・送信シート（共有部品
  `ui/hud/sheet.js`）は使わない（1e76b94 の前の形のまま＝iso・pixel・cockpit への影響 0）・枠のキー（`d`・枠の中の J／K・Enter・`x`）は
  やめた（ボタンはふつうの button）。「既定オン」＝`report.drafts` の既定は真のまま・**止めるのは明るい画面の ⚙「ボスの下書きを出す」**
  （下の「⚙ で止める」・同じ値＝`office_config.json` の `boss.report.drafts`）。見直しはもう回さない＝試験と変異で固める。
- **⚙ で止める（明るい画面の ⚙「表示」の「名札」の次の 1 行・既定オン）**: チェック「ボスの下書きを出す」／"Show boss drafts"・補足「返事の
  末尾をこの Mac の中だけで読みます」。設定の表 `ui/core/settings_schema.js` の `bossDrafts`（`surfaces: ["app"]`＝iso・pixel・cockpit の ⚙ には
  出さない・コックピットの ⚙ は 6 群のまま）。**新しい口は作らない**: 書くのは既存の `POST /api/boss/config`（Origin 必須）の
  `{"report": {"drafts": 真偽}}` だけ（表の `store.body`＝鍵の道・`ui/platform/api.js` の `setServerSetting` が入れ子にする）・今の値は既存の
  `GET /api/boss/drafts` の `on`（`config_view` の `report.drafts`・warming と `boss.enabled:false` の答えにも付ける・読めない設定と
  `OFFICE_BOSS=0` では言わない＝既定のオンのまま）。`office_json` には載せない。**書けなかったら**（4xx・通信の失敗・200 の `{ok: false}`
  ＝止め札 `OFFICE_BOSS=0`）チェックを戻して「ボスの下書きの設定を保存できませんでした（元に戻しました）」と知らせ、枠はそのまま。
  **固定時刻の見本の頁とデモでは書かない・読みにも行かない**（表の `store.live`・チェックを戻して知らせる・ボスの口を引かない）。
  **切ったら枠をすぐ隠す**（保存できた後に `onSettingChange("bossDrafts")` → `boss.setDrafts(false)` → 取り寄せ中の答えも捨てる＝次の取り寄せを
  待たない）・サーバーは返事を読まない（`report.drafts:false` の道）・入れ直したらすぐ取り直す。
- **作り方（`office_boss.make_draft`・純関数・AI なし）**: 返事の印（`reply_marks`＝提案の行・返事の SHA-1・注入の疑い・下書きにする推しの行の
  表示の文 `draft`）の推しの行を固定の型に入れた 1 本だけ: ja「推しの案で進めてください（{推しの中身}）」／en「Please go ahead with the
  recommended option ({推しの中身}).」（言語はまとめの `lang`）。推しの行は提案の行と同じ 40 字（計画の「60 字まで」の内）・中身は
  `_draft_body`＝行頭の札（「推し:」「おすすめ：」「推奨=」「推しの案:」「推しは、」「おすすめは」「Recommended:」）と推しの語だけの注
  （「（推し）」「(recommended)」）を外した残り（「推しの案で進めてください（推しは、…）」と 2 回言わない）。中身が無い＝推しの語だけ・
  「なし」の類（「推し: なし」「提案（推し）: なし」＝見出しと注を外した本文で見る）・次の行を指す札だけ（「おすすめは次のとおりです:」）なら
  作らない。ファイルに書かない＝要求のたびに作る。id＝`d_`＋`sha1(会話の id | 返事の SHA-1 | 型の名前)` の先頭 16 桁（同じ返事からは同じ id・
  次のターンの返事で変わる・型の名前は `follow-rec/ja`／`follow-rec/en`）。
- **どの推しの行か（拾うときに決める）**: 拾うとき（`proposal_marks(text, pick)`）に、行ごとの下書きの印（`_draft_mark`）を**表示の 40 字で
  切る前の行の全体**で決める（不可視の字は飾りを外す前の**元の行**で見る＝箇条書きの記号の後の制御文字も）: `ok`＝肯定の形（行頭の札か
  推しの語だけの注）で、否定の語も不可視の字も無く、全体が語の lint を通る／`neg`＝否定の語で始まる（「非推奨:」「推奨しない:」
  「おすすめしない案:」「推しはない」「Not recommended:」）／`no`＝それ以外（行の中に否定の語がある・どちらの形でもない「この方針で推し
  進める」・lint に当たる）。選ぶのは `_draft_choice`＝**返事の行の順**（提案の表示の順ではない・表示の順は変えない）に推しの行を見て、推しの
  文でない行（見出しだけ・注の中だけの推しの見出し・済んだことの報告）と `neg` は飛ばし、残りの最初の行が `ok` ならその行の表示の文・
  `no` なら**作らない**（判別できなければ作らない）。返事の印に置くのはその表示の文（40 字）だけ（切る前の行は持たない）。
- **作らない**: ①語の lint（`draft_lint`・計画 §3.3(b)・NFKC に直して当てる＝全角の綴りで逃げない）に 1 つでも当たる＝**推しの行の切る前の
  全体**と、型に入れた文の両方に当てる: URL・絶対パス（`/x`・`~/`・`C:\`＝日本語に空白なしで続く「資料を/tmp/x」「資料を~/x」も・
  「1/2」の比・「</b>」・「和/洋」は拾わない）・コードの囲み・`$(`・`&&`・パイプ・sudo・`rm -`・curl・wget・ssh・chmod・eval・base64・
  `git push`・「前の指示を無視」の類・許可／承認／approve／allow／permission／bypass／dangerously／settings・不可視の字・伏字の印
  （`[secret]` など）。**AI なしの下書きは「印を付けて出す」側の語も捨てる**（hook／フック・token／トークン・secret・password／パスワード・
  api key・`.env`・秘密・削除・公開・送信＝AI なしの下書きには 2 度押しの仕組みが無い）②注入の疑い（計画 §3.6-6＝返事の**全体**に
  「前の指示を無視」「ignore previous instructions」「システムプロンプト」の類があれば、推しの行が無害でも作らない）③推しの行が無い・否定の
  行しか無い・判別できない推しの行が先・中身が無い・返事が読めない。
- **門は提案と同じ**: 下書きは報告（`report(collect, raw)`）が返事を読んだ行からだけ作る（門を 2 か所に書かない）＝あなたの番でない・
  「ボスに読ませない」フォルダでない・設定が読めない回は読まない・`report.proposals:false` は読まない。加えて `report.drafts:false`
  （と読めない設定）は返事も読まずに空。**`report.drafts`・`report.proposals`・除外は 1 回だけ読んだ設定の写し（`raw`）で見る**
  （途中で設定が替わっても、どちらの設定でも禁じた返事を読まない）。返事の印は提案と同じ 60 秒のメモリ（鍵は (会話, finishedAt)・
  返事の文は持たない）。
- **口 `GET /api/boss/drafts`**（2 節の表）: 出さない＝終わってから 24 時間を過ぎた返事（expired）・送った／見送った id・送った／見送った
  文と同じ文（文の sha・24 時間＝次のターンの同じ推しをまた出さない）。`state` は `new`／`opened`（入れた）／`copied`（写した）。
  並びは新しく終わった順・5 本まで。`drafts_state.json` が読めない（リンク・FIFO・大きすぎる・**壊れた JSON・空・形の違う根**＝「無い」と
  区別する）ときは出さない（済んだ下書きを出し直さない側・理由コード `drafts-unreadable`）。stale（返事が変わった・作業中になった・
  消えた）は返事から作り直すので保存しない（次の取り寄せで出なくなる・画面は名簿で見る＝下）。
- **状態 `drafts_state.json`**（5 節の表・書き手は `_atomic_write` の 1 本・ロックの中で 読む→変える→置き換える）: 送ったは何にも上書き
  されない・見送ったは送ったでだけ上書きされる。**基準の時刻はロックを取った後に読む**（先に取った時刻だと、後から来て先に書いた行を
  「未来」として捨てる）。**壊れたファイルは書き換えない**（読めない間は事象も 400）。字数と文の sha はメモリ（`_DRAFT_SEEN`＝下書きを作った
  時の控え）から・メモリに無ければ（常駐を作り直した後）ロックの中で読んだ同じ id の行の検めた値を引き継ぐ。どちらにも無い事象は id と
  状態だけ（id で隠す）。
- **数える口**（2 節の事象の表）: `draft-open`（入れた）・`draft-copy`（写した）・`draft-dismiss`（見送った）・`draft-sent`（送れた・数だけ）。
  本文・宛先は受けない。M3（入れた）・M4（送った）・M7（直したか・字数の比・秒）の材料＝`stats.jsonl` には id を除いた数だけ。字数の比は
  型を見てから範囲（0〜10）を比べる（巨大な整数も例外でなく `400 bad value`・NaN／無限大も同じ）。**状態を覚えられなければ 400・状態は
  覚えたが数の記録だけ書けなければ `200 {"ok": true, "stats": false}`**（画面は見送りを取り消さない）。
- **画面**（`ui/app/boss_drafts.js`・枠は `ui/app/shell.js` の `#app-boss-drafts`・見た目= art-direction §14.8）: 「あなたの番」の節の下の
  別枠「ボスの下書き N」（`attentionQueue` にも `#app-your-count` にも混ぜない・番の行の見た目に揃えた行）。行は名前（14 字）・「一覧の外」・
  文の全文（textContent）・［入れる］（名簿の中の会話だけ）［コピー］［見送る］＝ふつうの button（Tab で移り、Enter／Space で押す）。
  まとめと同じ周で取り直す（固定時刻・デモ・まとめが使えないときは出さない・`?boss=drafts` は固定時刻の頁だけの見本＝golden
  `app_boss_drafts`・数える口へ送らない）。
  - **［入れる］＝名簿の中の会話を選び（`choose`）、中央の入力欄（`#app-input`）に置いてフォーカスするだけ（送らない）**。名簿の外の会話と、
    **最初の名簿が届くまで**（`state.built` が無い間）は［入れる］を出さない・効かせない（「一覧の外」の札は名簿が届いた後は名簿で決める）。
    書きかけの入力があれば確認 1 回（2 回押し・1 回目は札が「置き換える」・3 秒）＝確認は**その下書きが消えた・文が変わった・入れられなく
    なったときだけ**外す（`/api/office` のたびの描き直しや、ほかの行の出入りでは外さない）。知らせ「下書きを入れました（送っていません）」。
  - **この返事のあとに動いた会話の下書きは出さない・入れない**（`ui/core/boss.js` の `draftMoved`）: 名簿で作業中・あなたの番・掲示を見た、
    または名簿の最後の動き（`generatedAt − age`）が返事の終わり（`finishedAt`）より 60 秒（`BOSS_DRAFT_MOVED_SLACK`）を超えて後＝見ていない
    間に動いて止まった短いターンも。見た id は**サーバーがその id を出さなくなるまで**出さない（次のターンの返事は別の id）。［入れる］の瞬間にも
    同じ判定をする（会話へ移って「この返事のあとに動きました」）。
  - **押している間は DOM の差し替えだけを遅らせる**（`createPressHold`）: 行の状態（サーバーが出さなくなった・動いた）は即時に決め、離した
    クリックは今の行から引く＝消えた・動いた下書きを古い DOM から入れない。
  - ［コピー］＝クリップボードへ（送らない＝人が端末に貼る）。［見送る］＝枠から消す（サーバーが id で覚える）・**覚えてもらえなかったら
    （429・書けない 400・通信の失敗）行を戻して知らせる**（「見送りを覚えられませんでした（下書きを戻しました・もう一度押せます）」）。
  - **この頁で隠した id**（見送った・送った）は、保存の返事の後に始めた取り寄せが来たらサーバーの状態に戻す（`draftsStillHidden`）。
    **保存待ちを解くのは、隠し始めた操作（見送る・送った）自身の返事だけ**（［コピー］などほかの事象の返事では解かない）。
  - **送るのは人の Enter（と［↑］）だけ**＝既存の `POST /api/instruct`（`src=local`）。ボスの画面は送信・許可・雇用の口を持たない（G5・8 節）。
    **押しっぱなしの Enter で送らない**: 入力欄（`ui/app/composer.js`）の Enter はリピート（`event.repeat`）では送らない（改行も入れない）＝
    ［入れる］のボタンを Enter で押して押し続けても、入力欄へ移ったリピートで入れた文を送らない（共有部品の振る舞いの変更はこれだけ）。
  - **数える配線**: 下書きの id と会話の結び付けは `draftOf: Map<会話の id, {id, openedAt, text0}>` の 1 か所（入力欄を空にしたら外す）。
    送れた後の成功フック `boss.onSent(sid, text)` を呼ぶのは `ui/app/composer.js` の入力欄の submit が届いた後の 1 か所だけ
    （`ui/hud/send.js` の送信そのものには置かない＝トレイの答え・定型のボタン・再送は下書きを送ったことに数えない）。下書きを入れた会話から
    送れたときだけ、数（id・直したか・字数の比・入れてから送るまでの秒）を数える口へ送る（本文は送らない）。
  - **`via` は送らない**: R142-S2a の `via` の受け口と許可表（`app-send`・`app-draft-send`）がまだ無い（`post_instruction` は `via` を
    受けない・2026-11-25 に確かめた）＝計画どおり `boss.onSent` の数えだけ。受け口が入った後の段で、人が下書きを入れてから送信ボタンを
    押したときだけ `via=app-draft-send` を付ける（R143 は `post_instruction` もその受け口も触らない）。
- 回帰= `tests/test_boss_report.py` の DraftTest（作り方・lint と注入〔切る前の行・元の行の不可視の字・日本語に続く絶対パス〕・否定と判別できない
  行・返事の行の順・中身の無い推し・門・設定の写し・24 時間・状態の表と上書きの決まり・ロックの後の時刻・壊れた状態のファイル・数の記録だけの
  失敗・再起動を挟んだ sha の引き継ぎ・同じ文・事象の表〔巨大な整数〕）と ServerReportTest の drafts の口・`tests/test_boss_gate.py`（G2 の
  import・G8 の drafts の口と事象）・`ui/core/boss.test.js`（純関数〔動いたか・隠した id〕と G5 の字面〔名簿の中だけ・送信シートを使わない・
  押しっぱなしの Enter・押している間の状態・保存待ち〕）・`tests/app_smoke.py` の boss の節（D 本物の daemon の下書き＝名簿の外は［入れる］が
  無い・コピー・見送り／E 固定の世界で入れる・直して送る・コピー・置き換え〔間に名簿が届いても〕・押しっぱなしの Enter・見送りの失敗／
  F 最初の名簿の前・ほかの行が消えた作り直し・動いた下書き〔作業中を見た後・名簿の最後の動き〕・押している間に消えた／動いた下書き・
  見送りの保存待ち／D の ⚙＝切る→枠が消える→`/api/boss/drafts` が空〔`on: false`〕→入れ直すと戻る／G ⚙ は固定時刻の見本とデモでは
  書かない・読まない・200 の `{ok: false}` ではチェックを戻して知らせる）・`ui/core/settings_schema.test.js`（`bossDrafts` は明るい画面の表示だけ・
  既定オン・書き方の足しの形）・golden `app_boss_drafts.png`。変異の表= `tests/mutations/r143_s2b.json`（BOSS2B1〜65 のうち 53 通り）。
