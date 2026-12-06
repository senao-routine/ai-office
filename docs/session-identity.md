# 動いている会話の持ち主 — 契約・理由コード・確かめた事実

「どのプロセスが、今どの会話を書いているか」を推測でなく事実で言うための土台（R144-M3）。
端末の結び・続きから開く・開き直しの判定は、ここに書いた読み手と判定だけを使う。
この文書は人向けの正本。確かめた事実の値（真偽・数値・版）の正本は `server/cli_attest.json`、
実物の形の正本は `tests/fixtures/live/`（匿名化済み）。この 2 つはいつも同じ採取の回の値（6 節）。段の持ち分は末尾の表。

## 1. 識別の掟

- **I1** 時刻・cwd・名前・受信待機の心拍・transcript の更新時刻の近さで持ち主を決めない。
- **I2** 止める証拠は 1 つで足りる。「空いている」「閉じてよい」は独立した証拠が 2 つ以上揃ったときだけ。
- **I3** 判定は拒否・表示は保つ。端末と会話の結びは正の観測だけで更新し、失敗では何も書かない。
- **I4** 外のプロセスへシグナルを送らない（閉じてよいのは自分が起こした子だけ・tmux は tmux 自身の命令だけ）。
- **I5** アプリのコードは端末へキー列を作って書かない（運ぶのは画面の人の打鍵だけ）。
- **I6** 登録簿の鍵（`*.key`）を開かない。他プロセスの環境を読まない。`ps` の引数は先頭 400 字までをメモリの中だけで使い、API・診断・監査・ログに出さない。
- **I7** 判定は要求のたびに取り直す（画面の古い表示を信じない）。
- **I8** 状態はデーモンのメモリとローカルの API だけ。`office_json` と中継に載せない。

## 2. 一覧の読み手（`server/source_claude_bg.py`）

入力は `claude agents --json` の出力（公式に文書がある口）。純関数 `parse_live(raw, at=0.0) -> Live` が形を検めて数える。
CLI を起こすのは `read_live(bin_, env, timeout=5.0, max_age=None, newer_than=None) -> Live` の 1 本だけ（S1a）。

- **子を起こす口**は `office_proc.run_capture(argv, timeout, env, limit)` の 1 本（`office_common` には subprocess を入れない）。
  shell なし・stdin は DEVNULL・新しいセッション・env は渡した物だけ（親の環境を継がない＝鍵を渡さない）・上限時間と出力の上限
  （2MB）を超えたら**自分の子の群だけ**を SIGKILL で止める（子を回収する前だけ送る）・例外を外へ出さない。
- **実体の道筋と環境は呼び手から受ける**（`source_*` は `office_server` を import しない）。常駐は `_claude_bin()` と `_child_env`
  （PATH・HOME・LANG・TERM だけ）を渡す。道筋が無い・実行できないときは子を起こさず `no_cli`。
- **single-flight**: 同じ道筋と環境の照会は 1 本だけ走る。走っている照会が要求を満たすなら終わりを待って同じ結果を返し、
  満たさない（要求の時刻より前に始まった）なら終わりを待ってからもう 1 本起こす。キャッシュはプロセスごと。
- **`max_age`（表示）**＝最後の照会がその秒数以内なら使い回す。**`newer_than`（判定）**＝その時刻（monotonic）以降に始まった
  照会の結果だけ。どちらも無ければ「呼んだ時刻以降」の照会。`Live.at` は照会を始めた時刻。
- **既存の `agents_cli(home, now, timeout=5.0, *, bin_, env)` はこの読み手の上に載せ替えた**（S1a）。返す辞書は
  `parse_agents_json`（終了コード 0 で JSON として読めた出力だけ・ほかは `{}`）。キャッシュの寿命は呼び手の `now`
  で 10 秒（失敗も `{}` で 10 秒持つ）＝呼ぶ頻度は S1a の前と同じ。S1a の間は旧い `parse_agents_json` が実物の行を 0 件に落としていた
  （見える変化なし）。S1b で `parse_live` の薄い写しに直した（12 節）。
- 本物の照会（キャッシュでも待ち合わせでもない）のたびに、常駐が入れた観測の口（`set_live_observer`）を `(live, 所要, 読み取り済みの JSON)`
  で 1 回呼ぶ（8 節の数だけ・速く返す・例外は握る）。

**形の契約**（実物の形＝`tests/fixtures/live/agents.json`）:

| 行の種類 | 実物の形 | 読み手の扱い |
|---|---|---|
| `interactive` | 全行が `pid`（正の整数）・uuid の `sessionId`・整数（ミリ秒）の `startedAt` を持つ。ほかに `status`・`cwd`・`name`、待っているときだけ `waitingFor`。`state` は無い | 3 つのどれかを欠けば `bad`（判定は拒否・表示は続ける＝pid と sid が取れた行は `rows` に残す） |
| `background` | 裏のジョブ。止まった物（台帳）は `id`（sessionId の先頭 8 字）・`state`・`sessionId` を持ち、`pid` も `status` も無い。**生きている物は `pid`・`status` を持つ**（U15・2026-11-27・CLI 2.1.321・実物で 3 回: 起こして 0.1〜1.2 秒から `claude stop` まで・state が `done`／`blocked` でも＝state の語では生死が決まらない。起こした直後の約 1 秒だけ pid が無く state `working`） | `pid` があれば `rows`（動いている裏のセッション）・無ければ `ledger` に数だけ（生きているかは判定の veto＝14 節） |
| それ以外の `kind` | （未観測） | `unknown_kind` に数えて除外（`bad` にしない）・sid が取れれば `unknown_kind_sids` |
| オブジェクトでない要素 | （未観測） | `bad` に数える（形が変わった合図） |

`Live = (ok, why, at, rows, bad, ledger, dups, unknown_kind, unknown_kind_sids)`

| 欄 | 意味 |
|---|---|
| `ok` | 照会が成功し、`bad` が 0 |
| `why` | `ok` が偽の理由（下の表）。真なら空 |
| `at` | 呼び手が測った時刻（monotonic）。`parse_live` は時計を読まない |
| `rows` | pid を持つ行だけ。`Row = (pid, sid, kind, status, waitingFor, startedAt, cwd, name)`（`startedAt` は秒・`waitingFor` は 40 字まで） |
| `bad` | 形の契約を破った行の数 |
| `ledger` | pid の無い background の行の数（生きているかは判定の veto で決める） |
| `dups` | pid を持つ行が 2 本以上ある sid |
| `unknown_kind` / `unknown_kind_sids` | 知らない種類の行の数と、そのうち sid が取れた物（その会話は `free` と言わない・sid の取れない行が 1 本でもある回はどの会話も `free` と言わない） |

**`why` の理由コード**

| コード | 意味 | 出す所 |
|---|---|---|
| `disabled` | 設定で読み手を止めている（`OFFICE_AGENTS_CLI=0`） | `read_live`（S1a） |
| `no_cli` | CLI の実体が無い・実行できない・起こせない | `read_live`（S1a） |
| `timeout` | 上限時間を超えた（走っている照会を待つ上限＝上限時間＋2 秒を超えたときも） | `read_live`（S1a） |
| `exit` | 終了コードが 0 でない（読みの途中の失敗も） | `read_live`（S1a） |
| `too_big` | 出力が上限（2MB）を超えた | `parse_live`・`read_live` |
| `not_json` | JSON として読めない | `parse_live` |
| `not_list` | JSON の配列でない | `parse_live` |
| `bad_row` | 形の契約を破った行がある | `parse_live` |

## 3. プロセスの木（`server/source_procs.py`）

- 読む形は `PS_ARGV`（`/bin/ps -axww -o pid=,ppid=,tty=,lstart=,args=`）を `PS_ENV`（`TZ=UTC`・`LC_ALL=C`）で 1 回。
  ロケールが日本語だと `lstart` の綴りが変わり、登録簿の `procStart` と比べられなくなる＝C ロケールを必ず渡す。
- 木は `{pid: Proc}`・`Proc = (pid, ppid, tty, lstart, name, args)`。`parse_ps(text)` が純関数で組む（S1a の `read_tree` はこれを使う）。
- **種類は `args` の先頭語の basename で決める**。`comm` の列は 16 字で切れる（tmux のサーバーが `bi` になる）ので使わない。
  `expected_rows` だけは下の `claude_rest` で空白を含む道筋も読む（`Proc.name` の意味は変えない）。
- `expected_rows(tree)`＝「あるべき interactive の行」の pid の集合。`claude`／`claude.exe`（**tty の有無を問わない**・2026-11-24〜）から、
  部屋（Remote Control）の本体（サブコマンド `remote-control`・`--spawn`）・`--chrome-native-host`・会話でないサブコマンド
  （`agents`・`attach`・`logs`・`stop`・`respawn`・`rm`・`mcp`・`plugin`・`daemon`・`auth`・`doctor`・`update`）・
  1 回きりの旗（`--version`・`-v`・`--help`・`-h`＝常駐と道具が tty なしで起こす）・**裏の会話のプロセス**（サブコマンド `bg-spare`・`bg-pty-host`＝
  `BG_SESSION_SUBCOMMANDS`・2026-11-27〜）を除く。裏の会話 1 本は `claude bg-spare`（tty あり・一覧の background の行の pid）とその親の
  `claude bg-pty-host`（tty なし）で、daemon は予備の 1 組（tty なし）も起こす＝数えるとカナリアが裏の会話 1 本で +4（U15 で見つけた穴）。
  この除外は expected_rows だけ（一覧に載らない候補の表には入れない＝tty の bg-spare は一覧の行に載っている間だけ候補から外れる）。
  部屋の子（`--print --sdk-url`）・`--remote-control` 付きの対話・tty なしの `-p`（launchd が起こす物）・デスクトップアプリの中の会話
  （tty なし・実行ファイルの道筋に空白）は含む。行の数と比べる数え方はこの 1 本だけ。
  - **claude の読み方** `claude_rest(args)`（実行ファイルの後ろの語の並び・claude でなければ `None`・純関数）: 先頭語の basename が
    `claude`／`claude.exe`、か、最初の「 -」より前の部分の basename が `claude`／`claude.exe`（道筋に空白を含む実行ファイル＝
    `…/Application Support/Claude/claude-code/<版>/claude` は先頭語の basename が `Application` になる・前例は `where_label` の `gui` の読み方）。
    サブコマンドと旗は実行ファイルの後ろの語で見る（空白の道筋の切れ端を語 1 と取り違えない）。`Proc.name`・`_candidate`・
    `unlisted_candidates`・`where_label` は先頭語の basename のまま（別の数え方・名前も混ぜない）。
  - **確かめた事実**（2026-11-24 朝・本番）: 一覧の interactive 23 行・tty 付きだけを数えた旧い数え方 21 本・差 +2。行にだけある
    2 本はどちらもデスクトップアプリの中の会話（tty なし・道筋に空白・旗は `--output-format`・`--input-format`・`--verbose`・
    `--permission-prompt-tool`・`--allowedTools`・`--model` など・親の鎖はアプリの中の実行ファイル〔`disclaimer`・これは claude と読まれない〕→
    アプリ〔.app〕→ launchd）。新しい数え方で 23 本・差 0。11/23 には launchd が起こした tty なしの `claude -p` も interactive の行に
    載っていた。部屋の子（tty あり）は前から載る。tty なしの `claude.exe --chrome-native-host`（Chrome の子）は載らない。
    診断の「差が ±1 以内」は旧い数え方で 11/22 の 99.4% から 84.3% に落ちていた（`office_identity` がこの数え方を使う）。
  - 門= `tests/test_live_contract.py`（実物の採取の差 0・規則の各場合・合成の行・`claude_rest` の読み）・`tests/test_fixture_anonymity.py`
    （採取の道具が空白の道筋の claude を鎖ごと・空白を保って残す）・変異の表 `tests/mutations/r144_m3_canary.json`
    （`python3 tools/mutation_check.py <表> --json <リポジトリの外>`）。
- `read_tree(timeout=1.0)`＝`PS_ARGV` を `PS_ENV` で 1 回（`run_capture`・出力の上限 16MB＝引数の最長は 4 万字を超える）→ `parse_ps`。
  読めなければ `None`。
- `unlisted_candidates(tree, rows, now)`（純関数・`now` は epoch 秒）＝tty 付きの `claude`／`claude.exe` の候補のうち、一覧の行に
  載っていない物の pid。**除外表**（`expected_rows` とは別の数え方・名前も混ぜない）: `--print`（`-p`）・`--sdk-url`・`--spawn`・
  `--chrome-native-host` と、上の会話でないサブコマンド・`--` より後ろは見ない。起動から 15 秒未満の候補は起動直後の窓として数えない
  （`lstart` が読めない候補は止める側に数える）。**interactive の行が 0 本なら候補は若さを問わず全部**。返した物が 1 本でもある回は、
  判定の前提を満たさない（計画 3.1.8 の ①＝その回の判定は `unknown/query`・14 節）。診断に出す候補の形は `candidate_shape`＝閉じた記号（`resume`・`config`・
  `install`・`migrate-installer`・`setup-token`・`other`）だけ＝引数の語をそのまま出さない。
- `read_args(pid, timeout=1.0)`＝出口 B（S4）だけが使う 1 本の引数の全文（`/bin/ps -ww -o args= -p <pid>`・空白で割った語の並び・
  4,096 字を超えたら `None`・メモリの中だけ）。S1a は純関数 `parse_args_text` と形の試験まで。
- `read_registry(home, pids)`＝登録簿 `$HOME/.claude/sessions/<pid>.json` を渡した pid の分だけ**名前で**開く（一覧も `*.key` も開かない・
  リンクは辿らない・1MB まで）→ `{pid: (sessionId, procStart)}`。フォルダが無ければ `None`（登録簿の無い版＝食い違いに数えない）。
  `registry_mismatches(rows, tree, registry)` は interactive の行ごとに `missing`・`sid`・`start` を返す（木に居ない pid は見ない）。
- `read_registry_live(home, tree)`（S2b-1・判定の veto）＝`expected_rows(tree)` の pid の `<pid>.json` だけを開き、`procStart`（空白を詰めた形）が
  ps の `lstart` と一致する項目の sessionId の集合。木が無い・登録簿のフォルダが無いなら `None`（veto を使わない＝agents と ps の 2 源で動く）。
- `starting(kind, sid, tree, live=None, locks=None)`（S2b-1・純関数・起動中の証人）＝引数に会話の id を持つのに、まだ一覧の行にも書き手の印にも
  載っていないプロセスの pid（claude＝`claude_rest` の読み方で旗 `--resume`・`-r`・`--session-id`〔`=` の形も〕の値／codex＝先頭語の basename が
  `codex` で、位置引数の `resume`・`fork`〔`exec resume` も〕より後ろの語のどれかが会話の id＝サブコマンドの後ろと `exec` の後ろの旗の値の表は持たない
  〔`exec resume -o <ファイル> <id>` の値を id と取り違えない・止める側〕・値を取る大域の旗の値だけ飛ばす〔表は場所の札と共有〕）。行の pid と印を持つ pid は除く（`/clear` の後は引数の id が
  古い）。木が無い・読めない形は `None`（呼び手は「起動中なし」と読まない）。args は先頭 400 字だけ＝その先の id は見えない（15 秒後に候補が拾う）。
- `orphan_inbox_waits(tree)`＝親が 1（launchd）に替わった受信待機 hook（`office-inbox-wait.sh`）の本数（R-9・F27）。

## 4. 判定の答えと理由コード（S1c が Claude の側・S2b-1 が全部＝規則は 14 節）

| 項目 | 値 |
|---|---|
| 答え（`Verdict.answer`） | `free`（どこでも動いていない）／`here`（アプリの端末が持つ）／`hosted`（アプリ専用の tmux の窓にいて台帳にもある）／`elsewhere`（外で動いている）／`unknown`（確かめられない＝何もしない） |
| 場所の札（`elsewhere` のとき） | `tmux`・`gui`・`room`・`bg`・`exec`・`app_shell`・`other` |
| `unknown` の理由 | `dup`（同じ会話が 2 か所）・`unknown_kind`（知らない種類の行）・`not_listed_yet`（起こしたのに行がまだ無い）・`starting_elsewhere`（起動中の別のプロセスがある）・`stopping`（自分が閉じた子がまだ生きている）・`registry_only`（登録簿だけに居る）・`bg_live`（裏のセッションが生きている）・`query`（照会の失敗）・`shape`（形が変わった版） |

持ち主は「一覧の行の pid が端末の pid か」だけで決まる。Codex は一覧の代わりに書き手の印
（`$HOME/.codex/thread-writer-locks/<スレッド id>.lock`）を**開いているプロセス**で見る（印のファイルがあるだけでは生きている証拠にならない）。
S1c は `session_identity.verdict` の Claude の側（前提・`dup`・`here`・場所の札・行 0 本の `unknown_kind`／`not_listed_yet`／`stopping`）を置いた
（13 節）＝S1c は `free` と言わなかった。S2b-1 が `free` の前の証人（起動中の証人・生きた登録簿・裏のセッション・置き場の地図・Codex の印）と
`hosted` の分岐を足して全部にした（14 節）。

**知らない種類の行**（S1a・`source_claude_bg.unknown_kind_block(live) -> (全会話を止める, sid の集合)`）: sid の取れた行はその会話を、
sid の取れない行が 1 本でもある回はどの会話も `free` と言わない（`Live` は sid の取れない行の数を持たない＝「知らない種類の行の数 > sid の数」
で見る・同じ sid の 2 行も全部を止める側に倒す）。`bad` にはしない＝表示も他の判定も止めない。

**場所の札** `session_identity.where_label(tree, pid, app_pids=()) -> 札`（S1a・純関数・画面の言葉のためで安全の判断には使わない・
R142 の置き場の地図もこの結果をそのまま使う）。種類は args の先頭語の basename。まず自分の引数で決まる物、次に祖先を近い方から
1 つずつ見て最初に決まった物:

| 札 | 決め手 |
|---|---|
| `room` | 自分が `--sdk-url` を持つ claude（部屋の子）・祖先にサブコマンド `remote-control` か `--spawn` の claude（部屋の本体） |
| `bg` | 自分が `--bg`／`--background` の claude・祖先にサブコマンド `daemon` の claude（裏の supervisor）。U15（2026-11-27 に確かめた形）: 一覧の行の pid＝roster の `replPid`＝`claude bg-spare`（tty あり）→ 親＝roster の `pid`＝`claude bg-pty-host`（tty なし）→ 親＝`claude.exe daemon run`（ppid 1）＝行の pid も予備の 1 組も `bg` |
| `exec` | 自分か祖先が `codex` で、最初のサブコマンドが `exec`（値を取る大域の旗の値は飛ばす）。node の包みは codex と数えない |
| `app_shell` | 祖先の pid が `app_pids`（常駐が自分の pid を渡す＝アプリの端末の親）。渡さなければ言わない |
| `tmux` | 祖先に tmux（サーバー） |
| `gui` | 祖先に `.app/Contents/` の中の実行ファイル（最初の「 -」より前を見る＝空白を含む道筋も読む） |
| `other` | どれにも当たらない・pid が木に無い・鎖が切れた・輪になった・64 段を超えた |

時刻・cwd・名前は見ない（I1）。`host`・`unknown` は使わない。`hosted`（アプリ専用の tmux の窓）は札ではなく答え（S2b-1・R142-S3a の後）。

**置き場の地図**（R142-S3a・契約の正本= `docs/hosts.md`）: `office_hosts.snapshot()` が一覧の行と tmux の pane を pid の親子だけで結ぶ
（`kind` はこの札をそのまま入れる＝分類を 2 本にしない）。判定（S2b-1 の `verdict`）は地図 `Hosts` を引数 `hosts` として受け、
`hosted` の証拠＝行の pid が型 A の pane の子孫（`own`）＋その pane がアプリの台帳にある（`in_ledger`）・`hosts.unlisted` にある会話は
`free` と言わない（`unknown/not_listed_yet`）。地図は office_json に載せない（I8）。規則の全部は 14 節。

## 5. 確かめた事実（値の正本= `server/cli_attest.json`）

| 事実 | attest の鍵 |
|---|---|
| interactive の行は全部 pid・uuid の sid・整数ミリ秒の startedAt・status を持ち、`state` は無い | `claude.agents_json.interactive_rows_have_*` |
| background の行は pid を持たず `state` を持つ（止まった台帳） | `claude.agents_json.background_rows_have_*` |
| interactive の行数と `expected_rows` の差 | `claude.agents_json.interactive_minus_expected_rows` |
| 登録簿（`<pid>.json`）は interactive の行ごとに 1 つ・`procStart` は ps の `lstart`（UTC）と秒まで一致・sid も一致 | `claude.registry.*` |
| `--help` の effort の列と `--permission-mode` の選択肢（`default` が載っているか） | `claude.help.*` |
| ps: comm の列は 16 字・tmux の comm の basename は `tmux` でない・lstart は 5 語・ロケールで綴りが変わる・引数の最長 | `ps.*` |
| 印の `lsof -nP -w -F pcn0 --`（U9）: 開かれていない印も無い印も終了コード 1（無い印だけ標準エラーが出る）・開いている印は 0・混ぜると 1 でも開いている物は出る＝**終了コードだけでは区別できない**・`n` は実の道筋（シンボリックリンクを解いた形）・フィールドは NUL で区切る | `lsof.*` |
| Codex の自己申告（models_cache）の effort の列と、表（`ui/core/tools.json`）の Codex の行との突き合わせ | `codex.*` |

印は存在するパスにだけ `lsof` を渡し、存在するのに標準エラーが出たら「読めていない」（`unknown/query`）と扱う
（読み手= `source_codex.read_locks`・S2b-1・14 節）。生きている裏の会話の行（U15）の事実は採取の外（依頼元の確かめ・2026-11-27）＝attest には足していない
（attest は採取から数え直せる値だけ＝`tests/test_live_contract.py` の対の決まり）。形は `tests/_live_recorded.py` の `bg_session`（記録された形）で試験に入れた。

## 6. フィクスチャと匿名化（`tests/fixtures/live/`）

| ファイル | 元 |
|---|---|
| `agents.json` | `claude agents --json` |
| `ps.txt` | `PS_ARGV`（claude／tmux とその祖先の鎖だけ・claude は `expected_rows` と同じ読み方＝空白を含む道筋の claude も。`expected_rows` の pid の集合＝一覧の interactive の行の pid の集合） |
| `ps_comm.txt` | `ps -axww -o pid=,comm=,args=`（comm が 16 字で切れた実例） |
| `registry.json` | 登録簿の `<pid>.json`（interactive の行の分だけ） |
| `lsof_marks.json` | 使い捨ての印に対する `lsof`（U9 の 6 通り） |
| `self_report.json` | `claude --version`・`--help` の effort の列／`codex --version`・models_cache の effort の列 |

作り方（採り直し）は 2 通り。どちらも生の採取は匿名化が通った時点で消える（下の「生の採取の後始末」）。
- **見張り**（たまにしか居ない形を採る・7 節）: `python3 tools/shape_watch.py --until HH:MM --want room,waiting`（または `--once`）。
  部屋の子・返事を待っている行が 2 回続けて見えた瞬間に `probe_cli.py --capture`（`$TMPDIR` の下の新しい `aioffice-probe-*`）→
  `capture_fixture.py --kind live <採取> --out <候補>`（既定 `$TMPDIR` の下の `aioffice-live-candidate-<時刻>`＝匿名化済みの 6 ファイルと
  `cli_attest.json`）を回し、候補に欲しい形が残ったか・木と一覧が合うか（`expected_rows`＝interactive の行の pid）まで数える →
  候補を目で確かめて `python3 tools/shape_watch.py --apply <候補>`（6 ファイルと attest を**対で**写す・揃っていなければ何も写さない）。
- **手で 2 本**: `python3 tools/probe_cli.py --capture`（生の採取は `$TMPDIR` の下の使い捨て・リポジトリの中は断る・終了コード 0 の回は
  同じ回の確かめた事実 `attest.json` も採取先に書く）→ `python3 tools/capture_fixture.py --kind live <採取先>`（フィクスチャと
  `server/cli_attest.json` を**対で**書く）。

どちらの後も grep と目視・禁止語の検査・`tests/test_fixture_anonymity.py`・`tests/test_private_terms.py`・`tests/test_live_contract.py`
（`--apply` は回す試験の一覧を出す。フィクスチャの字を名指しする変異の表の `old` は `python3 tools/mutation_check.py --check tests/mutations/*.json`
で見つけて合わせ直す）。

**生の採取の後始末**（`capture_fixture.discard_raw`・2026-11-24〜）: `capture_fixture.py --kind live` は書き出しが全部済んだら、生の採取
（実物の値が入ったフォルダ）をその場で消す＝人に消してと頼む手間をなくし、実物の値が残る時間を短くする。消すのは生の採取だと分かるときだけ:
採取先そのものがシンボリックリンクでない・解決した先がリポジトリ（作業ツリーと元のリポジトリ＝`probe_cli.inside_repo`）の外・名前が
`aioffice-probe-` で始まる・書き出し先（`--out`・attest）を中に持たない・中が probe_cli の書く物（`probe_cli.CAPTURE_FILES` と `registry/` の下の
`<数>.json`）だけでシンボリックリンクが無い。どれかが外れたら消さずに理由を 1 行出す（書き出しは済んでいる＝終了コードは 0 のまま・そのときは
手で消す）。消し方は調べた名前で 1 つずつ（ファイルは unlink・フォルダは空のときだけ rmdir＝調べた後に増えた物は巻き込まない）。`--keep-raw` で残す。
断った回（attest が無い・漏れ・数の不一致など）は消さない＝規則を直して同じ採取で撮り直す。probe_cli が書く物を足したら `CAPTURE_FILES` にも
足す（足さないと後始末が「書かない物」で断る・`tests/test_live_contract.py` が赤）。

**フィクスチャと attest は同じ採取の回の値**（2026-11-24 まで、フィクスチャは 11-24 の採取・attest は 11-20 の採取〔interactive 21 行〕の
ままで、どの試験も気づかなかった）。`capture_fixture.py --kind live` は、採取の `attest.json` が無い・読めない・置けない値がある
（`probe_cli.attest_problems`）・採取そのものを `probe_cli` と同じ数え方（`summarize` → `attest_of`）に通して数え直した値と 1 つでも
違う（型ごと・鍵の欠けと知らない鍵も・日付は `meta.json` の採取の時刻の日）なら断り、フィクスチャも attest も書かない。
数え直せない鍵（採取に入らない事実＝lsof の版・ロケールで lstart の綴りが変わるか・`--permission-mode` の選択肢と、今の表
`ui/core/tools.json` に依る数）だけは attest の値のまま（`LIVE_ATTEST_NOT_IN_CAPTURE`）。書き先は `--attest-out`（既定＝`--out` が既定の
`tests/fixtures/live` なら `server/cli_attest.json`・`--out` を別に指したら `<out>/cli_attest.json`＝試しの回で server を書き換えない）。
元の値の残りを数える門は attest にもかける（attest の日付だけは採取の日と一致を確かめた公開の事実＝attest の中では数えない。
11-24 の採取で、捨てた引数の 1 つが採取の日と同じ字だった）。対が崩れると `tests/test_live_contract.py` が赤（attest の一覧の行数・版・
登録簿・effort の列・models と ultra の無い数・`interactive_minus_expected_rows` を、フィクスチャから数えた値と型ごと比べる）。

**匿名化の規則**（`capture_fixture.py --kind live` だけが行う）: キーと型は実物のまま・値だけ作り直す。
cwd は `/fixture/<n>`・name は `s-<n>`・sid と uuid は n から決定的（先頭 8 字も n）・pid は小さい番号へ振り直す（親子と相対の順は保つ）・
ps は claude／tmux とその祖先の鎖だけに絞り、他プロセスの引数は捨て、claude の引数は旗の名前と会話でないサブコマンドと裏の会話のプロセスの
サブコマンド（`bg-spare`・`bg-pty-host`＝`expected_rows` が外す印・消すと切り出した木で interactive の行に数える）だけ残す
（旗は `claude --help` に載る物と、部屋・Chrome 連携の内部の旗だけ。旗の形をした値の切れ端は値として捨てる。`--help` の旗の一覧が無い採取は断る。
権限の確認を飛ばす類の旗〔`--dangerously-…`・`--allow-dangerously-…`〕は `--help` に載っていても落とす＝使い方の癖を公開物に出さない）・
claude かどうかと実行ファイルの後ろの語は `expected_rows` と同じ読み方（`claude_rest`）＝空白を含む道筋の claude（デスクトップアプリの中の会話）も
その祖先の鎖ごと残し、道筋は**空白を含む形のまま** `/fixture/bin/App Support/<名前>` にする（元の道筋は漏れ検査に入れる）・
ホームの下の実行ファイルは `/fixture/bin/<名前>`・知らない名前は別名・登録簿の tmux の項はセッション名を作り直す・
lsof は印の名前を作り直す・自己申告は版と effort の列だけ（モデルの名前は `m-<n>`）・
時刻（一覧と登録簿の時刻・ps の `lstart`・登録簿の `procStart`）は全体を同じ差で架空の日付（2001-01-01 を「今」）へずらす
（間隔と順序と `procStart`＝`lstart` の一致は保つ）。書き出す前に、置き換えた元の値・ホーム・ユーザー名・ホスト名が
1 つでも残っていないかを数え、残れば書かない（短いホスト名は語として数える）。

**採取に居ない形**: 採取はその瞬間の木だけを写す。今のフィクスチャ（2026-11-24 の昼の採取・デスクトップアプリの中の会話が生きている）は、
部屋を電話から使っていない時刻で、部屋の子（`--print --sdk-url`）が居ない（部屋の本体は居る）。部屋の子を見る試験（`expected_rows` に入る・場所の札
`room`・置き場の地図で画面なし）は、前の採取（2026-11-20）に記録された形を今の採取の部屋の本体の下へ足して見る（`tests/_live_recorded.py` の
`room_children`・tty と lstart は本体と同じ・登録簿の入口は `sdk-cli`・tmux の項は本体の pane）。実物の部屋の子が居る採取では足さず、
実物の（子, 本体）を返す（足した行と実物が重なって試験が空振りしない）。待っている行（`status` が `waiting`）も昼の採取には居ない＝
前の採取（11-24 の朝）に記録された形（`status`・`waitingFor`）を 1 行に当てる（`waiting_rows`・実物の待っている行が居れば当てない）。
エディタ直・Terminal の会話も記録された形を `tests/test_session_identity.py` の足す行に置く（名指しする実物の行の pid は、採り直して
役がずれたら赤＝`test_named_real_pids_keep_their_roles`）。部屋の子の居る時刻に採り直せば、実物の行でも同じ守りが見られる
（その瞬間を待って採るのが見張り `tools/shape_watch.py --want room,waiting`・7 節）。

## 7. 確かめの道具（`tools/probe_cli.py`）

- `--readonly`: 読み取りだけで形と数を確かめる（名前・パス・id は出さない）。`--json` で同じ要約を JSON で。
- `--capture [DIR]`: 生の採取を DIR にだけ書く。終了コード 0 の回は同じ回の確かめた事実 `attest.json`（`--write-attest` と同じ中身・0600）も書く
  （0 以外の回は書かない＝その採取は `capture_fixture.py --kind live` が断る）。フィクスチャと `server/cli_attest.json` は capture_fixture が対で書く
  （6 節・対が崩れると `tests/test_live_contract.py` が赤）。採取は capture_fixture が通った時点で消える（6 節の後始末）。
- `--write-attest PATH`: 確かめた事実を書く（終了コード 0 の回だけ）。
- 読むのは CLI の `--version`・`--help`・`agents --json`、`/bin/ps`、登録簿の `<pid>.json`、使い捨ての印の `lsof`、Codex の版と effort の列だけ。モデルは呼ばない・会話は起こさない。
- 前後で既定の設定（`.claude/settings.json`・`.codex/config.toml`）の sha1 を比べ、変わっていたら止める（終了 3）。`.claude.json` は動いている会話が常に書く状態のファイルなので、変化は知らせるだけで止めない（`changed_shared`）。
- 終了コード: 0＝形は契約どおり・差は ±1 以内・U9 の形どおり／1＝形か数が合わない／2＝測れない／3＝既定の設定が確かめの間に変わった。

**見張り `tools/shape_watch.py`**（2026-11-24・たまにしか居ない形が居る瞬間に採り直す・手で起こす道具＝定時の仕組みにはまだ載せていない）:
- 形: `room`＝部屋の子（ps の木の claude で `claude_rest` に `--print` と `--sdk-url` の両方＝`tests/_live_recorded.is_room_child` と同じ読み方）・
  `waiting`＝返事を待っている行（`claude agents --json` の interactive の行で `status` が `waiting` か `waitingFor` を持つ）。`--want`（既定 `room`）。
  主の形は `room`（`--want` に無ければ `waiting`）。主の形の同じ物（同じ pid／sessionId）が `--interval` 秒（既定 30・1 以上）を空けて 2 回続けて
  見えたら採る（立ち上がりの瞬間を避ける）。ほかの形は主の形が居る回だけ見て（一覧の照会を無駄に起こさない）、続いて見えてから `--grace-min` 分
  （既定 10）まで待ち、来なければ居る形だけで採る。期限の最後の回は待たない。読めなかった回は居ないに数える。
- `--until HH:MM`（次に来るその時刻まで見続ける）／`--once`（今 1 回の確かめ＝居れば `--interval` 秒後にもう 1 回だけ見る・grace は待たない＝
  定時の仕組み向け）。採る道は 6 節の見張り（probe_cli の終了コードが 0 でなければその採取を消す・匿名化が断った回は生の採取を残す・
  候補に欲しい形が残らない／木と一覧が合わない候補は使わない）。残らない・合わない回は、採る間に起動か終わりが重なった見込み＝
  `--interval` 秒の後に 1 回だけ取り直す（前の候補は残す・`--out` を渡されていれば `<out>-2` へ・2026-11-24）。probe と匿名化の断りは
  取り直さない（同じ事をしても揃わない・生の採取を増やさない）。`--keep-raw` は capture_fixture へ渡す。`--claude` で実体を渡せる。
- 読むのは ps の木（`source_procs.read_tree`）と一覧（`source_claude_bg.read_live`・最小の環境）だけ。出すのは数と道筋だけ（pid・id・引数は出さない）。
  生の採取は probe_cli の門のまま（リポジトリの中は断る）・一時フォルダと候補の置き場（無いか空のフォルダ）もリポジトリの外だけ。本番の常駐には触らない。
- `--apply <候補>`: 6 ファイルと `cli_attest.json` がちょうど揃い、普通のファイルだけ・JSON が読める・attest に置けない値が無い候補だけを、
  `tests/fixtures/live/` と `server/cli_attest.json` へ対で写す（写し先の隣の一時ファイルへ全部写してから名前を替える・途中で失敗したら替えた物を
  元のバイト列へ戻す＝片方だけにしない）。写した後に回す試験の一覧を出す。
- 終了コード: 0＝採れた（`--apply` は写した）／1＝採ったが probe か匿名化が断った・取り直しても候補に欲しい形が残らない・木と一覧が合わない（`--apply` は
  写す途中の失敗＝写し先は元のまま）／2＝使い方の誤り（`--apply` は候補が揃っていない・形が違う＝何も写さない）／3＝期限まで（`--once` は今）
  続いて見えなかった。
- 門= `tests/test_shape_watch.py`（実物の CLI は起こさない＝読み手・子の起こし方・時計を差し替え、採取は合成の世界を probe_cli の入口に通す）・
  後始末の門= `tests/test_live_contract.py` の `CaptureAttestPairTest`（⑩）・変異の表 `tests/mutations/r144_m3_raw.json`。

## 8. 公開物の門（`tests/test_private_terms.py`）

フィクスチャ・文書は公開物に入る。禁止語の検査は禁止語リストの語しか見ない＝緑でも私的な名前については何も言わない。
この門は、公開リポに入るファイル（git の追跡物と新しいファイル − `.gitignore` − `tools/_publish_excludes.sh` の EXCLUDES）の語を、
**語の SHA-256 の先頭 16 桁の表**（`tests/private_terms.sha256`・平文を置かない）と照合する。

- 語を足す: `python3 tools/private_terms.py add < 語の一覧`（1 行 1 語・端末からなら画面に出さずに 1 語ずつ）。平文はどこにも書かない。
  日本語の字を含む語は字数を添えて持ち、文の中の同じ字数の部分にも当たる。英数の語は語として当たる（部分には当たらない）。
- 照合: `python3 tools/private_terms.py check`（unittest でも回る）。当たれば件数と file:line だけを出す（語を出さない）。
- 表に入れるのは、本人の別のリポジトリや自動化の固有の綴り（スクリプト名・置き場の名前など）。本人の OK の後に入れる。

## 9. 段の持ち分

| 段 | 持つ物 |
|---|---|
| S0a | `parse_live`・`Row`・`Live`／`source_procs` の `Proc`・`parse_ps`・`expected_rows`／`tools/probe_cli.py`／`capture_fixture.py --kind live`／フィクスチャ／`server/cli_attest.json` の骨／この文書の骨／公開物の門 |
| S1a | `office_proc.run_capture`・`read_live`・`agents_cli` の載せ替え（返す形は今のまま）・`read_tree`・`unlisted_candidates`・`read_args`・`where_label`・`unknown_kind_block`・観測の数（`office_identity`）・診断の 1 行・門 G1（`tools/identity_gate.py`）・verify 8/8 のカナリア（`probe_cli.py --readonly`） |
| S1b | `parse_agents_json` の最小の直し（`parse_live` の薄い写し）・一覧の名前を employees と中継へ写さない・止め札 `agentsOverlay`・重ねの数（診断の 1 行）・`tools/identity_gate.py --snapshot`／`--mismatch`（12 節） |
| S1c | `link_for_term`・`verdict`（Claude の側）・`TermView`・`Verdict`・`Term.owned_pids`・端末の結び（`term_link_once`・`/api/term/list` の `linkState`・`identityAgeSec`）・画面の表示の結び（cockpit の葉・明るい画面の `state.keyBound`・端末の会話が替わっても宛先は替えず 1 行と［切り替える］）・明るい画面の `switchSelected`（13 節） |
| S2a | 起動の引数の正本（`term_spec`・`server/office_tools.py`）・置き場の分岐の口（`place`）・候補（`GET /api/term/targets`）・旗の門と手元の台帳・監査 `term_open`・表の検査（`tools/check_tools_table.py`）・選び口（11 節） |
| S2b-1 | `verdict` の全部（`hosted` の分岐・行 0 本の証人・Codex の 4 分岐）・Codex の印の読み手（`read_locks`）・起動中の証人（`starting`）・登録簿の veto（`read_registry_live`）・裏のセッションの veto（`bg_live_sids`）・閉じている途中の会話（`office_pty.stopping_sessions`）・`GET /api/term/verdict`・明るい画面の場所の札と 1 行・R2-7 の「閉じた」・カナリアの穴（`bg-spare`・`bg-pty-host` を数えない）（14 節） |

## 10. 観測の数と門 G1（S1a・`server/office_identity.py`）

画面も判定も変えない（観測だけ）。常駐（`office_server` の `main` が serve する間だけ・`OFFICE_IDENTITY=0` で止める）が数える。

- **数え方**: 一覧の読み手の本物の照会のたびに、照会したスレッドで数を足す（CLI を新しく起こさない＝`agents_cli` の 10 秒おきの照会に乗る）。
  1 分に 1 回まで、その照会と同じころの ps の木（`read_tree`）と登録簿（`read_registry`）を裏の 1 本のスレッドで読んで比べる
  （ps も登録簿も走査の道には入れない＝走査を遅くしない）。
- **置き場**: `$HOME/.claude/office_identity_stats.json`（0600・`{v, hours:[1 時間の行]}`・10 分ごとに足し込む・14 日より古い行は削る）。
  書くのは件数と閉じた記号だけ（本文・パス・コマンド・セッション id・名前を書かない）。`office_json` と中継に載せない（I8）。
- **1 時間の行の鍵**: `q`（照会）・`qok`（JSON の配列が返った）・`why`（失敗の理由別）・`lat`（所要の度数・境は 0.1〜5 秒）・
  `ri`／`rbad`（interactive の行と形の破れ）・`uk`／`ukq`／`ukall`（知らない種類の行・それで `free` を止めた回・全会話を止めた回）・
  `keys`（鍵の新種〔`KNOWN_ROW_KEYS` に無い鍵〕の行があった回）・`dupq`・`obs`／`tfail`（木との観測・ps を読めなかった回）・
  `dok`／`dd`（行の数と `expected_rows` の差が ±1 以内の回・差の度数）・`cand`／`cshape`（候補に `free` を止められた回・候補の形）・
  `rego`／`regm`／`regp`（登録簿を見られた回・食い違いの種類別・**続いた**食い違い＝5 秒以上あけた次の観測〔1 分以上後〕でも同じ pid）・
  `orph`（親が launchd に替わった受信待機 hook の本数の最大）。
- **診断の 1 行**（`/api/diagnostics`・ja/en・`office_diag.identity_line`）: 直近 24 時間の上の数と、常駐のメモリにある直近の観測の
  場所の札の数（`tmux 12・gui 5・room 6` のように）。閉じた鍵の表に無い物は捨てる＝名前・パス・sid・引数は混ざらない。
- **門 G1**（`python3 tools/identity_gate.py`・統計のファイルだけを読む・終了コードで答える）: (a) 照会 500 回以上・成功率 99% 以上・
  p95 が 2.5 秒以内 (b) interactive の行の pid・sid・startedAt が 100%・鍵の新種 0・知らない種類の行 0 (c) 行の数と `expected_rows` の
  差が ±1 の観測が 95% 以上 (d) 登録簿との食い違い（続いた物）0。終了コード 0＝進む（S1b・S1c・S2b-1）／1＝止まる（S1b 以降を止め、
  S1a だけで運用する）／2＝データ不足（照会 500 回・観測 30 回・記録の幅 23 時間・記録のある時間 12 のどれかに足りない）。`--json` で同じ判定と数・
  `--result <道筋>` で `{id:"U1", go, why, at}` を書く（リポジトリの中は断る＝作業フォルダへ）。

## 11. 新しく始める（S2a・アプリの端末版）

**実物で確かめた事（U7・2026-11-22・本人が実行・1 語の返事だけの 13 回・前後で既定の設定は不変）**: 表 `ui/core/tools.json` の今の行は、実物の CLI がどれも受け取った。Claude＝4 つのモデルを `--effort low` で各 1 回・最軽量のモデルの `xhigh` と `max`・上から 2 番目のモデルの完全名に `[1m]` を付けた形・`--permission-mode manual`、どれも終了 0 で、答えたモデルは指定どおり。`--permission-mode default` も受け取った（help の列挙には無い別名＝表の一覧には足していない）。Codex＝3 つのモデルを `model_reasoning_effort=low` で各 1 回・上から 2 番目のモデルの `ultra`・最軽量のモデルの `max`、どれも終了 0 で、起動の見出しのモデルと effort は指定どおり。**分からない事**: 「受け取った」は断られずに答えたという意味で、effort が黙って下げられていないかは、この確かめでは見えない（Claude は effort を出力に返さない）。`[1m]` の行は表にまだ足していない（指定しなければ本人の既定のモデルで起きる）。

判定に依らない（動いている会話の持ち主を見ない）。既定のモデルを書き換えないことと、起こす引数を 1 本にすることが芯。

- **起動の引数の正本**（置き場に依らない 1 本）: `office_server.term_spec(kind, session, model, effort, mode, extra_flags=(), launch=None)` →
  `(argv, gate, 理由)`。Claude= `[bin, --session-id <新しい uuid>, (--model m)?, (--effort e)?, *旗]`／Codex= `[bin, (-m m)?, (-c model_reasoning_effort=e)?]`／
  シェル= `[shell, -il]`。**指定しなければ旗を付けない**（いつも打つ `claude`・`codex` と同じ）。`mode` は今 `new` だけ（続きからは S2b-2）。
  `launch`＝起動の場（`_launch_context(kind, cwd)` が起動の前に 1 回決める `{home, cwd, env}`＝`_launch_home` の HOME・端末の cwd・
  `_pty_env` の env）。argv は変えない（旗の門が版を引く場と控えの道筋＝下の「旗の門」）。端末は同じ `launch` の cwd と env で起こす。
  値は `server/office_tools.py` の `check`（表 `ui/core/tools.json` から引き直す・表が壊れていれば指定なししか通さない）。**表の「壊れている」の
  基準は `office_tools.table_errors` の 1 本**（実行時の `parse_table` と開発時の `tools/check_tools_table.py` の内側の検査が同じ関数＝開発時に赤の
  表は、実行時も有効な表が無い扱い・知らない欄では落ちない）。引き継ぐ旗は
  `check_flags`（**旗の許可リスト 1 つ**＝`--remote-control [名前]`・`-n`／`--name <名前>`・`--permission-mode <閉じた正の一覧の値>`）で、
  呼び手を信じずに `term_spec` の中でも検め直す。閉じた正の一覧は表の Claude の行の欄 `permissionModes`（実物の `--help` の列挙に合わせた
  `manual`・`acceptEdits`・`plan`・`auto`）。**表を有効に読めていない間（表が読めない・壊れている・Claude の行の一覧が空）は、旗は空の並び
  しか通さない**（`--remote-control`・`-n` も `bad_flag`）。権限の確認を飛ばす旗（`--dangerously-skip-permissions`・
  `--allow-dangerously-skip-permissions`・`--permission-mode bypassPermissions`）は `skip_permissions`、道筋を値に取る旗・位置引数・知らない旗・
  同じ旗の 2 回目は `bad_flag`。名前の値は字・数字・空白・`_ - . / : ( ) ・`・120 字まで・先頭が `-` でない・制御文字なし。
- **口** `POST /api/term/open`（Origin 必須）: 読む鍵は `kind`・`projectId`・`cols`・`rows`・`model`・`effort`・`remoteControl`（真偽）・
  `name`（文字列）・`place` だけ（旗の文字列そのものは受けない・`resume` は `bad_resume`）。`place`＝`app`｜`borrow`｜`pty` の 3 語だけ
  （3 語以外・空・型違い・`null` は `bad_place`・使えない置き場は `place_unavailable`＝黙って別の置き場へ替えない）。既定（使える中の既定＝
  型 A が使えれば型 A・使えなければアプリの端末・間借りは明示したときだけ）を使うのは**鍵が無いときだけ**。置き場の起こし口は器
  `_PLACE_OPENERS`（型 A＝R142-S3b-1・間借り＝R142-S4c がつなぐ・同じ `term_spec` の argv をそのまま渡す）＝**S2a で使えるのはアプリの端末だけ**。
  子の環境は `launch` の env＝`_pty_env`（`USER`・`LOGNAME` を含む・鍵になりうる変数は渡さない・`HOME` は `_launch_home`）。
- **候補** `GET /api/term/targets`（loopback＋CSRF・`office_json` に載せない・**パスを返さない**）: `{targets:[{projectId, name, claude, codex, hint?}],
  places:{usable, default}, gate:{claude, codex}}`。候補＝Claude の記録＋人が使った Codex の会話の cwd（`source_codex.local_projects`＝
  `originator` が TUI・Desktop かつ `thread_source` が `user`）を同じフォルダで畳み、新しい順に 24 件まで。worktree の根（親か祖父が
  `worktrees`）・一時の置き場・実在しない・絶対パスでないフォルダは外す。列の無い古い表は Codex だけの候補を出さない。
  **候補の `name` は人が付けた表示名（projects_index）でも、パスの形（`/` か `\` を含む・`~` で始まる）か空ならフォルダの末尾の名前に置き換える**
  （末尾の名前も空＝根のフォルダは候補にしない）。**返す候補の中で名前がぶつかった物にだけ `hint`＝親フォルダの名前 1 語**（絶対パス・
  ホームからの道筋は返さない・親がホームそのものなら `~`・表示できない字は落として 40 字まで・中継に載せない）。選び口は `名前（hint）` と出す。
  応答の名前と hint に道筋が無いことは試験で固定（`tests/test_term_targets.py`）。
  「一時の置き場」の根は本番では固定の一時の置き場と今の一時フォルダ。試験だけが `OFFICE_SCRATCH_ROOTS`（区切りは `os.pathsep`）で差し替える
  （チェックアウトが一時の置き場の下でも、正常系のフォルダと除外の対象を分ける・本番の条件は緩めない）。
- **旗の門**（計画 3.5 (c)(d)）: 旗つきの起動のたびに、起動の前の既定の設定（子に渡す HOME＝`_launch_home` の下の
  Claude= `.claude/settings.json` の `model`・`effortLevel`／Codex= `.codex/config.toml` の、どの表にも属さない `model`・`model_reasoning_effort`）を
  控え、30 秒後に**同じ道筋**を比べ直す（`OFFICE_HOME`＝この常駐が記録を読む置き場とは別＝子が読む設定を比べる）。不変で、**起こした端末の子が
  窓の間ずっと動いていたら**その版を手元の台帳 `OFFICE_DATA/cli_attest_local.json`（0600・`{schema, tools:{道具:{版:{state, at, keys?}}}}`・
  値は書かない）に `verified`、変わっていたら `blocked`（変わった鍵の名前）と書き、通知と監査（`term_flag_gate`・`saved`＝台帳に書けたか）に鍵の名前と
  前の値を出す。窓の間に子が終わっていた回（引数を断ってすぐ終わった・閉じた）と、生死を答えない置き場の回は `ended`＝`verified` を書かない
  （変わっていれば `blocked` は同じ）。`blocked` の版では model・effort の指定を `flag_blocked_version` で断る（指定なしでは開ける）。止めた版は
  **常駐のメモリにも持つ**（台帳に書けなくても、その常駐の間は止まる・書けなかったことも通知と監査へ）。設定 `cliFlagsStrict`
  （`office_config.json`・真偽の true だけ）が真なら `verified` の無い版（版が読めない回を含む）も断る。版は CLI の `--version` の**接尾辞まで含めた
  字面**（`1.2.3-alpha.1` と `1.2.3` は別の鍵・32 字まで）・**旗つきの起動では実際に起こす実体の版を、端末と同じ起動の場（`launch` の cwd と
  env）でその場で引く**（プロジェクトごとに版を切り替える shim でも、起こす版を鍵にする・この照会は常駐の控えに混ぜない）。選び口の札と
  診断は常駐の場の 10 分の控え。版が読めない回は `verified` を書かない（変わったら `?` で `blocked`）。台帳は読むときに行の各欄の型を検める
  （state が `verified`／`blocked` 以外の行は無いもの・`at` は整数でなければ 0・`keys` は文字列の並びでなければ空＝**1 行の壊れで口全体を
  落とさない**・`blocked` は keys が壊れていても `blocked` のまま）。設定を読めたと言い切れない形は比べない（`unknown`＝
  `verified` も `blocked` も書かない・既定の形では通る・厳しい形では未確認なので断る）: UTF-8 でない・JSON の根が辞書でない・値が文字列でも null でもない／
  TOML（書き方に沿って文を区切る・標準ライブラリだけ＝注釈・4 種の文字列・並び・インラインの表〔1.1 の改行と末尾の , も〕・数・真偽・日時〔日付と
  時刻の間の空白 1 つも〕は、対象の鍵に当たらない限り行の終わりまで飛ばす＝複数行の文字列や並びの中の「model = 」を鍵にしない）で、対象の鍵に
  当たりうる引用した鍵（逃がし文字つきを含む）・点つきの鍵・表の見出しの先頭・文字列でない値・複数行の文字列・逃がし文字つきの値・同じ鍵の
  2 回目と、文の区切りを読めない形。新しい版の最初の 1 回は通す（設定の置き場の写しで先に確かめる形は U16 の後）。
  診断に 1 行（今の版・台帳の状態・`server/cli_attest.json` の版との差）。
- **監査** `term_open`（`office_actions_audit.jsonl`）: `tool`・`model`／`effort`／`remoteControl`／`name`（指定の有無の真偽）・`place`（3 語のどれか）・
  `result`（`ok` か理由コード）・`ms`。本文・パス・cwd・名前・モデルと effort の値は書かない。
- **画面**: 明るい画面の「＋ 新しいセッション」の「道具とモデルを選んで始める…」（`ui/app/model_picker.js`・共有のモーダル＝開いている間は
  J／K・数字が後ろへ届かない）。既定は「指定しない（既定のまま）」・effort の候補は選んだモデルの列だけ・置き場の項は使える物が 2 つ以上の
  ときだけ・アプリの端末のときは「アプリの更新（配備）で閉じます」。起こした端末は会話の鍵 `pty:<端末 id>` で中央に出し、会話が一覧に
  現れたらその会話へ選び直す。まだ会話の無い端末は左の「アプリの端末」（`ui/app/open_terms.js`）に並び、見出しの［端末を終える］で閉じる。
  起こせた後も、**一覧（`/api/term/list`）が届いて中央に出すまで選び口は「起動中…」のまま開いている**（覆う面＝待つ間に後ろの会話へ打てない・
  閉じてから中央に出すまでは同じ手順の中）。送ったときにフォーカスはダイアログの枠へ移す（ボタンが止まっても Esc が効く）。中央に出す（選択と
  フォーカスを移す）のは、送った時から人が別の操作をしていないときだけ（選び口を開いたまま待っていた・選びの世代 `state.selectSeq` が同じ・
  ほかの面が開いていない）。外れたら一覧に足すだけと知らせ 1 行。選び口を閉じた後に断られたら知らせで伝える。起こせた（id がある）後に一覧の
  取り直しだけが失敗したら「端末は開きました。一覧を読み直せませんでした」（起こせなかったとは言わない・選び口は閉じる＝起こし直させない・取り直しは
  端末の一覧の見回り 3 秒ごとが続ける）。注意書きは言い切らない（「この起動にだけ指定します。CLI が既定の設定を書き換えたときは、気づいた時点で
  知らせて、その版では指定を止めます」）。
- **表の検査** `tools/check_tools_table.py`: 「CLI を回せない」（無い・起こせない・0 以外で終わる＝⚠・終了 0）と「help が表を裏づけない」
  （0 で終わったのに `--effort` か `--permission-mode` の列挙が無い・列挙に表の値が無い＝赤・終了 1）を分ける。片方の列挙だけ取れたら取れた方を照合する。
- 門= `tests/test_term_models.py`・`test_term_defaults.py`・`test_term_flag_gate.py`・`test_term_targets.py`・`test_check_tools_table.py`・
  `tests/app_smoke.py` の S2a の節（`--only-new-session` で節だけ）・`ui/core/tools.test.js`。

## 12. master の不具合の修理（S1b・見える変化つき）

**直した物**: 走査（`scan_office`）は 10 秒おきに `claude agents --json` を読んでいたのに、overlay の索引 `parse_agents_json` が `state` と `pid` の
両方を求めていた＝実物の一覧（interactive の行は `state` を持たない・background の行は止まった台帳で `pid` を持たない）がいつも 0 件になり、
agents の待ちが `state` に一度も届いていなかった（`sources.claude.agentsCli` もいつも偽）。

- **索引**（`source_claude_bg.parse_agents_json`）＝`parse_live` の薄い写し（形の読みは `parse_live` の 1 本）。入るのは `parse_live` が `rows` に
  残す行（pid と sid の取れた行＝interactive と、動いている background）。interactive は `state` を問わない。形の契約を破った行も pid と sid が
  取れれば入れる（表示は続ける）。pid の無い background（止まった台帳）は待ちも pid も持たない＝索引に入れない（`parse_live` の `ledger` に数える）。
  写すのは `kind`・`pid`・`status`・`waiting`（`waitingFor`〔40 字まで〕か `status` が `waiting`）・`cwd`・`startedAt` だけ＝**名前は索引に入れない**。
  同じ sid の行が 2 本あれば後の行（旧い版と同じ）。
- **overlay**（`source_claude_bg.overlay`）: `ask` が無く agents が待ちの行は `state` を `waiting` にする（`ask` があれば変えない・待ちでなければ
  transcript の `state` のまま・あなたの番〔`approvalMin`・`question`〕には触らない）。名前は bg（jobs の状態ファイル）の物だけを写し、agents の行の
  名前は employees へ写さない（employees の `name` は中継の許可リストにある＝写すと会話から作られた文が Cloudflare・スマホへ出る）。`pid` は今までどおり
  ローカルだけ（許可リストの外）。
- **止め札** `agentsOverlay`（`office_config.json`・真偽の `false` のときだけ止める・鍵が無い／真偽でない値は有効＝出荷時は有効）。走査のたびに読む
  （`scan_office` の頭の設定の読み）＝書き換えた次の走査で効く・本体と中継の配達員の両方・再起動も plist の変更も要らない。止めると索引を空にする
  （`agentsCli` も偽＝S1b の前と同じ見え方）。一覧の照会は止めない（10 節の観測の数は続く）。照会ごと止める `OFFICE_AGENTS_CLI=0` は plist の環境変数
  ＝常駐 2 本の入れ直しが要る（常用しない）。
- **走査の道の設定**（`_scan_config`・差し戻し 1・2）: ファイルは 1 回だけ読み（`load_config` の受け皿 `outcome`＝その 1 回の結果が missing・ok・broken）、
  その結果で分ける: 無い＝既定・読めた＝その設定・読めない（権限・入出力の失敗・不完全な UTF-8・深すぎる入れ子）と壊れている（JSON として読めない・
  根が辞書でない・走査が辞書として使う `projects` が辞書でない／鍵が文字列でない／項目が辞書でない）＝そのプロセスで**同じ道から**直前に読めた設定
  （まだ無い・道が違えば既定）＝走査ごと落ちない・止め札も最後に読めた値のまま（勝手に有効へ戻さない）。覚えるのは道と本文で、返すときに読み直す
  （深い入れ子でも写しで落ちない・同じ辞書を呼び手と共有しない）。本体と中継の配達員の両方の走査が通る。`load_config` の意味は変えない（書き込みの
  道も使う＝読めない回に既定を返すと書き戻しで設定を消す）・`officeName` の既定を足す後処理は `_finish_config` の 1 か所を共有する。走査の側も、
  形の崩れた `projects` では当たらない扱い（`project_config_key`・`project_label`）＝落ちない。
- **state の定型の言葉**（差し戻し 1）: `parse_session` が state から作る言葉（resting＝`verb`「休憩中」・`target` は空／waiting で `kind` が `said`＝
  `verb`「指示待ち」）は `_state_phrase` の 1 か所。走査は重ね（agents・bg・hook の記録）の後の最後の state に合わせ直す（`_align_state_phrase`）:
  掲示（ask）のある行・transcript の止まった理由と中断の行・**最後の行に止まった理由（`err`）か中断がある行**（25 秒以内に hook の記録の
  `StopFailure` だけが理由を運ぶ回を含む・差し戻し 2）・state が替わらなかった行はそのまま。最後に working などへ替わった行は、定型を置く前の言葉
  （`parse_session` の `estimate`＝transcript から作った `verb`・`target`）に戻す＝言葉を新しく作らない。画面（`activityText`・`activityGloss`・
  字幕）は `verb`・`target`・`state` を読むだけ。`avatarMode=project` の組（差し戻し 2）は、state を一番動いている人から・言葉を代表から採るので、
  S1b の前から「作業中」と「指示待ち」が同じ席に並びえた＝`group_by_project` に走査の `estimate` を渡し、代表の定型の言葉だけを組の state に
  合わせる（代表のセッション＝宛先・掲示は変えない・office_json に項目を足さない・1 人 1 組の既定の形では何も変わらない）。
- **重ねの数**（門 G2 の e・診断の 1 行「agents の待ちの重ね」）: 直近の走査の、画面に出す行のうち `cand`＝`ask` が無く agents が待ちと言った行・
  `changed`＝そのうち overlay で `state` が `waiting` に替わった行（元から `waiting` の行は入らない）・`kept`＝`changed` のうち最後（hook の記録の重ねの後）
  まで `waiting` の行。走査したプロセスのメモリにだけ持つ（`office_json` と中継に載せない）。止めてある間は「止めてある」と出す。

**見える変化**（計画 3.6 の宣言）: `state`（agents が待ちと言う行が `waiting` に）・部屋の席の区分（resting から waiting に替わる人は lounge から desk へ）・
timeline と留守中のまとめの `waiting` の区間・散歩の人数・`sources.claude.agentsCli`（真偽のまま中継へ）。あなたの番は `state` で決まらない＝変わらない見込み。
差し戻し 1 で足した変化（state の定型の言葉を最後の state に合わせた）: 30 分超の行が agents の待ちか bg の入力待ちで waiting になると「休憩中」は
「指示待ち」（said の行・最後の発言つき）か transcript の言葉へ／bg が終わって resting になった said の行は「指示待ち」から「休憩中」へ／bg が新しく
動いている 30 分超の行と hook の記録で working になった行は transcript の言葉（said の行は「報告中」）へ。掲示のある行の言葉は今までどおり。
差し戻し 2: 止まった理由のある行（hook の記録の `StopFailure` だけが理由を運ぶ回を含む）は言葉を替えない（差し戻し 1 の形では「報告中」が
「指示待ち」に替わった）／`avatarMode=project` の組は代表の定型の言葉を組の state に合わせる（組が working の間の「指示待ち」は「報告中」へ）。

**配備の前後の比較**（`python3 tools/identity_gate.py --snapshot [--json]`）: 動いている常駐の `GET /api/office`（画面と同じ口・`X-Office-Local`・`--port`）か
`--office <保存した office_json>` を 1 回読み、件数だけを出す: `state` ごとの人数（全員と Claude）・あなたの番・裏（bg）・席の区分（desk／meeting／lounge／
queue／external＝`ui/core/world.js` の `zoneOf` の写し）・散歩してよい人（`ui/core/life.js` の `canStroll` の写し）・`sources.claude.agentsCli`・timeline
（`$HOME/.claude/office_timeline.sqlite` を読むだけ・在るかの確かめも同じ例外の扱いの中・2 つの読みは 1 つの読み取りのトランザクション）の
`state=waiting` の区間の合計秒（直近 1 時間・24 時間・全員と Claude・開いた区間は最後の state の記録まで）。数への変換は JS の `Number` に寄せる
（float に入らない巨大な整数は ±無限大＝画面の `JSON.parse` と同じ・例外で止めない）・深すぎる入れ子の JSON は「office を読めない」。
写しが画面の関数と同じ答えになることは `tests/test_identity_snapshot.py` が node で照らす。終了コード 0＝全部数えた／2＝読めない所（途中で切れた応答を含む）か、
形の崩れた所（必須の配列 `employees`・`roster` と `sources.claude` の `bg`・`agentsCli` が無い・型が違う・要素が辞書でない＝`problems` に閉じた名前で並べる）が
あった（読めた分は出す・正当な空の配列は 0 件）。
配備の前に記録し、配備の後 1・24・48 時間に同じ数え方で比べる。名前・パス・会話の id は出さない。
★`/api/office` は画面と同じ口＝まだ画面が受け取っていない許可の掲示があれば、画面の計器（`office_funnel` の `ask_seen`）に 1 行が足される。

**食い違いの一覧**（`python3 tools/identity_gate.py --mismatch [--json]`・門 G2 の f）: `claude agents --json` を 1 回（常駐と同じ実体と最小の環境）と、
表示の窓の中の transcript（読むだけ・transcript だけから推定した `state`＝掲示〔ask〕の上書きの前・`parse_session` の `estimate`＝掲示の有無で照らす結果が
変わらない）を照らし、「動いている／止まっている」が逆の行だけを出す（agents の `busy` と transcript の `working` が動いている・agents の `idle`／`waiting` と
transcript の `waiting`／`resting` が止まっている・ほかの語は照らさない）。出すのは番号・印（uuid の形の会話の id は先頭 8 字・それ以外は入力に由来しない
`row-<一覧の中の元の位置〔1 から・parse_live が落とした台帳の行なども数える〕>`＝形の破れた短い id を丸ごと出さない）・agents の `status`・transcript の
`state` だけ（計画 3.1.5 の決め・名前とパスは出さない・診断には出さない）。
**裏のシェルの行は数えない**（2026-11-24・本番で確かめた）: ターンを終えた後も Bash の道具のシェルが裏で動いている会話は、一覧は `busy`・transcript は
`waiting`／`resting` と言う＝どちらも正しい。ps の木を 1 回読み（`read_tree`）、会話の pid の**直の子**に、シェル（`SHELL_NAMES`）で引数に
`/shell-snapshots/` を持つ物がある行の、この組（`busy` と止まっている）だけを照らさずに `aside` に数える（ほかの組は今までどおり照らす・
ps が読めない回は外さない＝多めに出す側・引数の中身は出さない）。受信待ちの hook（`office-inbox-wait.sh`）の有無では分けない
（`idle` の会話にも `busy` の会話にも居る）。裏で動くサブエージェント（子のプロセスが無い）はこの印で分けられず、逆の行に残る。
終了コード 0＝逆の行が 2 本以下／1＝3 本以上／2＝測れない（一覧が読めない・照らせる行が 0）。

- 門= `tests/test_live_contract.py`（索引が実物の形を 0 件にしない）・`tests/test_sources_claude_bg.py`・`tests/test_scan_office.py`（止め札を走査のたびに
  読む・重ねの数）・`tests/test_relay_agent.py`（agents の行にだけある名前が中継の出力に出ない・`RELAY_TITLES=0` でも）・`tests/test_office_diag.py`・
  `tests/test_identity_snapshot.py`・変異の表 `tests/mutations/r144_m3_s1b.json`（`python3 tools/mutation_check.py <表> --json <リポジトリの外>`）。

## 13. 端末と会話の結びと、画面の追従（S1c）

`/clear` は同じ pid のまま sessionId だけが替わる（計画 F3）。アプリの端末の `session` を一覧の pid の行で結び直し、cockpit の葉・明るい画面の
**表示**を同じ端末に付いて行かせる。**結びの追従と画面の追従は同じ段・同じ配備**（追従だけを先に出すと cockpit の葉が端末から外れる＝計画 N7）。
**本人の裁定（2026-11-27・AskUserQuestion「宛先は本人が替える」）**: 画面は同じ端末を出し続ける（表示だけ追う）。入力欄・指示シート・数字キーの
宛先は自動で替えず、「この端末は新しい会話に移りました［切り替える］」を出して 1 クリックで替える。**計画の S1c の完了条件「selected が追う」は
「selected は替えず 1 行と［切り替える］」に替えた**（別モデルの見直し 2 回目〔high 4〕の、追従で宛先が替わる穴の種類ごと無くす）。

- **結び**（`session_identity.link_row_for_term(term_view, live) -> Row | None`・`link_for_term(term_view, live, locks=None) -> sid | None` はその行の sid・
  純関数）: 照会が成功し形が契約どおり（`ok` かつ `bad` が 0）・端末の子が生きている・この端末の行がちょうど 1 本のときだけ行を返す。端末の行（`_term_row`）は
  順に ①**端末の子の pid の完全一致の行** ②**前に結んだ書き手（`writer`＝最後に結んだ行の pid）の行**＝ただしその pid が今もこの端末の中（`owned`）に
  居るときだけ（書き手が終わった後の pid の使い回しでよその会話へ結ばない）③**まだ一度も結んでいない端末だけ**、端末の中の pid（`owned`）の行のうち
  **sid が端末の今の session（＝起こしたときに `--session-id` で渡した会話）と同じ行**がちょうど 1 本ならそれ（包み＝shim・node の子が claude のとき）。
  起動時の会話の行がまだ無く、同じ端末の `claude -p`（別の会話）の行だけがある回は結ばない＝`unseen` のまま・書き手にしない（見直し 2 回目 high）。
  **結んだことのある端末は、書き手の行が無い回に中のほかの子（`claude -p` など別の会話）へ付け替えない**
  ＝最後の結びを保つ（別モデルの見直し 1 回目 high・2026-11-26。包み 100 の中の claude 200 と結んだ端末で、200 の行が一時的に消えた回に同じ端末の
  `claude -p` 201 の会話へ移っていた）。結ぶのは Claude の端末だけ（`LINK_KINDS`・シェルの端末は会話を持たない・Codex の端末は書き手の印＝S2b-1）。
  照会の失敗・行なし・形違い・行 2 本は `None`＝**呼び手は何も書き換えない**（I3・R2-4）。時刻・cwd・名前は見ない（I1・`tests/test_identity_rules.py` が AST で見る）。
- **端末の控え** `TermView(id, kind, pid, alive, session, owned, writer)`（pid・書き手はメモリの中だけ）・`Term.owned_pids()`＝{子の pid} ∪ 端末を制御端末に
  持つ pid（master を握っていて子が生きている間だけ＝掟 8・それ以外は空）。**`ps` は入力のロック（`_fdlock`）の外で待つ**＝ロックの中では「master を
  握っている・子が生きている」だけを見て、`ps` の後にもう一度同じロックで確かめる（`_fd_open` は False から True に戻らない＝待つ間ずっと握っていた）。
  崩れていたらその名簿は使わない（空）。打鍵・大きさの変更を `ps` の間（最長約 2 秒）止めない（見直し 1 回目 medium）。
- **書く口**（`server/office_pty.py`）: `session` を書き換えるのは `Term.relink(pid, sid, now, writer)` だけ＝子が生きていて pid が照会の前の控えと同じとき
  （挟み撃ちの後ろ側）・`writer` は結んだ行の pid（正の整数でなければ書かない）＝次の照会の控え（`link_view` の `writer`）にだけ載る。sid の無い回は
  `link_missed`＝何も書かない（状態だけ）。`Term.public()` に足すのは `linkState`（閉じた語 `none`＝結びを持たない〔シェル・Codex・終わった端末〕／
  `unseen`＝まだ行を見ていない〔起こした時の値〕／`ok`＝最後の照会で行を見た／`kept`＝前に見たが最後の照会では見られなかった〔最後に見た値のまま〕）と
  `identityAgeSec`（最後の正の観測からの秒・整数・無ければ null）だけ＝**pid・argv・cwd・書き手は載せない**。**session・生死・終了コード・結びの状態と
  観測の時刻は 1 回のロックで写す**（間に relink が入っても「新しい sid・unseen・null」のような実在しなかった組を返さない・同じロックを取る `viewers()` は
  ロックの外・見直し 1 回目 low）。
- **回し方**（`server/office_server.py` の `term_link_once`・`start_term_link`）: 常駐の serve の間だけの裏の 1 本。**生きた Claude 端末が 1 本以上あるときだけ**、
  `TERM_LINK_EVERY`（4 秒）に 1 回まで、読み手 `read_live` の 1 本（`_agents_reader` の実体と最小の環境・新しい照会・上限 `TERM_LINK_TIMEOUT` 3 秒）で
  一覧を読み、端末ごとに `link_row_for_term` → `office_pty.relink`（行の sid と行の pid＝書き手）。0 本なら照会 0 回。中の pid（`ps -t`）を読むのは、
  完全一致の行が無く、書き手が端末の子そのものでない端末だけ（まだ結んでいない端末・包みの中の claude と結んだ端末＝書き手が今もこの端末の中かを見る）。
  結びの状態は端末のメモリと `/api/term/list` だけ（`office_json`・中継に載せない＝I8）。`OFFICE_AGENTS_CLI=0` なら照会は `disabled`＝何も書かない。
  `/clear` から `/api/term/list` の session が替わるまでの目安は数秒（照会の周期 4 秒＋照会の所要＋一覧の CLI の反映・実物の値は下の ③）＝
  画面はさらに一覧の取り直し（3 秒）を足した時間で追う。
- **判定の Claude の側**（`verdict(kind, sid, *, live, locks, terms, tree, registry, bg, hosts, stopping) -> Verdict(answer, term, host, where, status, reason)`）:
  前提（照会の成功と形・前に結んだ生きた Claude の端末の書き手の行がこの照会に有る）→ 行 2 本・dups・知らない種類の行にも同じ sid は `unknown/dup` →
  行 1 本: claude の生きた端末の行（`_term_row`）なら `here(端末の id)`／アプリの端末の中（`owned`＝シェルの端末の子・claude の端末の中の別の会話）は
  `elsewhere/app_shell`（**シェルの端末の中の claude は here にならない**）／ほかは `elsewhere/<where_label>` → 行 0 本: 知らない種類の行にだけ居る
  `unknown/unknown_kind`・生きたアプリの端末がその sid を見せている `unknown/not_listed_yet`・自分が閉じた子がまだ生きている `unknown/stopping`・
  それ以外 `unknown/query`（**S1c は free と言わない**）。別プロセスは `terms=()`＝here は返らない。Codex は S2b-1 まで `unknown/query`。
  計画 3.1.3 の前提 ①（一覧に載らない候補・起動から 15 秒の若さ＝時刻が要る）と、`hosts`・`registry`・`bg`・`locks` の入力は S2b-1 が読む
  （S1c の `verdict` は受けるだけ）。S1c の時点で `verdict` を呼ぶ道は無い（S2b-1 の `GET /api/term/verdict` と S3 が呼ぶ）。
  ★S2b-1 で全部にした（14 節）＝行 0 本は証人が揃えば `free`・① は判定の前提・Codex は書き手の印。
- **画面の表示の結び**（両画面の決まり・本人の裁定 2026-11-27）: 選んだ会話をアプリの端末が持っていたら、その端末の id を控える（明るい画面は
  `state.keyBound`・cockpit は葉ごとの `leafKeys`・どちらもメモリだけ）＝**表示はこの端末に付いて行く**（端末の id で引く＝`forSession(sid)` が空に
  なっても端末は消えない）。端末の会話が `/clear`・`/resume` で替わっても**選び（明るい画面の `state.selected`・cockpit の葉の sel）・入力欄の値・
  下書き・フォーカス・回答キーの宛先・指示シートの宛先・会話の操作ボタンは替えない**＝見出し（cockpit の 1 枚のときは足元）に 1 行「この端末は新しい会話に
  移りました［切り替える］」（ja／en の対・textContent）。押したら本人の選びとして新しい会話へ（一覧・台帳に無ければ端末の鍵＝明るい画面 `pty:<id>`・
  cockpit `term:<id>`）＝今の本人の選び（明るい画面の `select`・開いた端末の一覧の `show`／cockpit の `select`）と同じ道（選びの世代・下書きの保存・
  シートの向け直しと閉じる・フォーカス）。結んだ端末が生きている間は結びを保つ（会話が替わっても・同じ会話を見せる端末がほかにあっても、sid の先頭一致で
  別の端末へ結び直さない）・［切り替える］と開いた端末の一覧の選び直しは押した端末に結ぶ（同じ会話を見せる端末が 2 本でも）。本人が一覧・台帳で
  同じ会話を選んだときは、中央に出す端末（先頭一致）に結ぶ＝見えている端末と打鍵の宛先は同じ。
- **自動で選びが替わるのは、選んでいた会話が一覧・台帳から消えたときだけ**（S1c の前からある道）: 結んだ端末が生きていれば端末の鍵（明るい画面
  `pty:<id>`＝入力欄を持たない・会話のキーが効かない／cockpit `term:<id>`＝1 枚の埋め直しで台帳の先頭へ移さない・見直し 1 回目 medium）・無ければ
  今までどおり一覧の先頭。cockpit はそのとき**古い会話を宛先にした指示シートを閉じて知らせる**（送らない・「相手が変わったので下書きを閉じました
  （送信していません）」・自動で別の会話へ向け直さない）。端末の新しい会話が一覧・台帳に現れたら、端末の鍵から会話へ選び直す（R144-M3-S2a の道・
  同じ端末に結ぶ）＝鍵には入力欄も会話の宛先も無いので、選び直しで替わる前の宛先が無い。
- **cockpit の葉**（`ui/cockpit/index.js`）: 葉が端末を引けたら葉の id に端末の id（会話の鍵＝cockpit の綴りは R111 からの `term:<端末 id>`＝明るい画面の
  `pty:<端末 id>` と同じ物）と結んだときの sel を控え（`leafKeys`）、葉は鍵で端末を引く（`leafTerm`）。**まだ効いている結び（葉の sel が結んだときのまま・
  端末が生きている）は sel の先頭一致で上書きしない**（`bindLeaves`）。**1 端末 1 ペイン**: 本人の選びで端末を出す葉ができたら、鍵で同じ端末を出していた
  別の葉の結びは外す（その葉は sel の会話の表示に戻る・`term:<id>` の葉は空に＝`claimTerm`）・sel の先頭一致で引いた端末をほかの葉が鍵で持っていれば
  出さない（同じ xterm を 2 つのペインへ移さない・見直し 2 回目 medium）。選んだ時点で端末の一覧がまだ新しい会話を知らなければ、その葉は会話の表示
  （端末は前の葉のまま＝前の葉の［切り替える］で移せる）。結んだ端末が記録の無い新しい会話へ移っても、選んでいる会話に記録があれば作業ビューのまま
  （`hasRecord`＝表示の形を勝手に替えない）。足元の「指示を書く」「ターミナルを前へ」の相手は足元に出している会話（選んでいる会話・`term:<id>` なら
  その端末の会話＝見直し 2 回目 medium）。結びを外すのは葉の sel が本人の操作で替わった・端末が一覧から消えた・葉が無くなった・1 端末 1 ペインのとき。
  保存の木には入れない（読み直した後は sel から引き直す）。
- **明るい画面**（`ui/app/index.js`・`activity.js`）: 選ぶ相手を替えるのは `switchSelected(sid, {terminal, term})` の 1 本（`select`・`apply` の選び直し・
  `open_terms.js` の端末を出す／会話へ選び直す／終えた後）＝今の入力欄を今の相手の下書きとして保存し（鍵 `pty:<id>` は入力欄を持たない）、新しい相手の
  下書きを読む（**下書きは sessionId ごと**）。作業ビューの端末は `liveTerm`＝結んだ端末（`boundTerm`）→ sid の先頭一致 → 鍵の端末の順。1 行は
  `movedTerm`（結んだ端末が選んでいる会話と別の会話を見せている）。端末の一覧が変わったときにするのは結びの取り直し（`bindKey`）だけ＝自動の
  `switchSelected`・追従の前の blur・同じ会話の端末 2 本で鍵へ替える道は無い（見直し 1 回目の 2・6 と見直し 2 回目の high 3・4 は、選びを自動で
  替えないので起きない）。ボスの下書きの［入れる］（`choose`→入力欄）は選んだ会話の下書きのまま残る。
- **残る形・分からない所**: ①結んだことのある端末で書き手の行が一時的に無い回（`/clear` の切り替えの瞬間など）は、中のほかの子の行で結ばない＝表示は
  前の値のまま次の回で追う。包みの中の claude（書き手）が終わって包みだけが生き残った端末は、最後の結びのまま（中の新しい claude には結び直さない）・
  その間の判定は ② の前提で `unknown/query`（端末が終われば外れる）。②表示の結びはメモリだけ＝ページを読み直す間に `/clear` された端末は、古い会話の
  選びのまま端末を引けない（端末はタブ・開いた端末の一覧に出る）。読み直した時点で同じ会話の端末が 2 本あれば、先頭一致の端末に結ぶ。
  ③（検収役の実物の通し・2026-11-26）起こしてから最初の結び（unseen→ok）まで 4.1 秒・最初の sid は起動時の sid と同じ・`/clear` の Enter から
  `/api/term/list` の session が替わるまで 2.6 秒と 1.3 秒（0.25 秒おきに見た）・その間 `kept` は一度も出なかった（切り替えの間も `ok` のまま＝一覧の行が
  消える回は見えなかった）・`/api/term/list` に pid・argv・cwd の鍵は無い・stderr の term_link の警告 0。作り変えの後（2026-11-27・初回の結びは
  起動時の会話の行だけ）の 3 回目も同じ: 最初の結び 4.1 秒（起動時の sid）・追従 2.3 秒と 1.6 秒・`kept` 0・pid 等の鍵なし・警告 0。
  ④（見直し 1 回目の後に残した「鍵で保った端末がタブ・開いた端末の一覧に出ない」）今の答え: 自動で鍵へ替えなくなった＝選びは会話のまま・タブも一覧の
  行もその会話で、端末は中央に出ている。端末の新しい会話が台帳・一覧にまだ無い間は、その端末はタブ（cockpit）・開いた端末の一覧（明るい画面）にも出る。
  ⑤（「追従で外したフォーカスの後のキーが画面のキーになる」）今の答え: 自動の追従も blur も無くなった＝フォーカスと入力欄は選んでいる会話のまま
  （続けて打った文字・数字はその入力欄へ）。⑥選んでいる会話を結んだ端末が新しい会話へ移った後、入力欄・シートから送る宛先は古い会話（受信箱に残り、
  その会話がどこかで再開したら届く）＝1 行が出ている間に送るかは本人が決める。
- 門= `tests/test_term_link.py`（`test_link_prefers_exact_pid_over_children`・`test_first_link_through_a_child_needs_the_launch_session`・
  `test_linked_writer_is_kept_and_never_moves_to_another_child`・`test_failed_query_keeps_links`・`test_wrapped_writer_is_remembered_across_queries`・本物の pty の
  書く口・`test_owned_pids_waits_for_ps_outside_the_input_lock`・`test_owned_pids_is_empty_when_the_child_ends_during_ps`・
  `test_public_snapshots_the_link_under_one_lock`・`/api/term/list`）・`tests/test_session_identity.py`（`test_shell_term_child_is_app_shell`・
  `test_first_child_row_is_here_only_for_the_launch_session`・`test_here_follows_the_remembered_writer_only` ほか判定の表）・`tests/test_identity_rules.py`
  （I1・I5・`session` を書くのは relink だけ）・`tests/test_signal_sites.py`（シグナルを送る場所の許可リスト＝R143-S3a の実行器の 1 行は着地したら足す）・
  `tests/test_office_pty.py`・`tests/test_scan_office.py`（裏の 1 本の配線・書き手を渡す・走査は結びを書かない）・`tests/cockpit_term_smoke.py
  --only-session-follow`（13〜17）・`tests/app_smoke.py --only-term-follow`（1〜7）（偽の claude＝`tests/_fake_agents_cli.py`・`/clear` と `/resume <sid>`・
  子の環境は `OFFICE_AGENTS_CLI=1`・本物の claude もモデルも呼ばない）・変異の表 `tests/mutations/r144_m3_s1c.json`（39 件・S2b-1 で
  S1C15〔S1c は free と言わない〕を外した＝S2b-1 が証人つきで free と言う形に置き換えたため・38 件）。

## 14. 場所の札（S2b-1・読み取りだけ）

「読まずに分かる」（`docs/why.md`）＝選んだ会話がどこで動いているかを見出しの札で一目に、外で動いている会話には 1 行の理由と 1 つの次の一手。
**書く操作は無い**（外の pid へ signal を送らない・tmux へキーを送らない・本人の窓に触らない・設定を書かない）。判定と札は手元の画面だけ（I8）。

**判定の規則**（`session_identity.verdict(kind, sid, *, live, locks, terms, tree, registry, bg, hosts, stopping, now)`・純関数・計画 3.1.8）:

| 段 | 答え |
|---|---|
| 前提 | 照会の失敗→`unknown/query`・形の破れ（`bad_row`・`not_list`）→`unknown/shape`・② 前に結んだ生きた Claude の端末の書き手の行が無い→`query`・① ps の木に一覧に載らない候補（`unlisted_candidates`・15 秒より古い tty の claude・`now` が無ければ若さを見ない）がある→`query` |
| 行 2 本 | 同じ sid の行が 2 本・`dups`・行 1 本で知らない種類の行にも同じ sid → `unknown/dup` |
| 行 1 本 | claude／codex の生きた端末の行（`_term_row`）→ `here`（端末の id・status）／アプリの端末（シェル・claude・codex の端末の中＝`owned`・のぞき窓は数えない）→ `elsewhere/app_shell`／pid を持つ background の行 → `elsewhere/bg`（state の語に依らない＝U15）／地図 `hosts` で型 A の窓（`own`）かつ台帳（`in_ledger`）→ `hosted`（地図で確かめられない sid＝`stale`・地図が引けずその sid が無い → `query`・台帳に無い窓と間借りの窓は下の `elsewhere/tmux`）／それ以外 → `elsewhere/<where_label>` |
| 行 0 本 | 知らない種類の行にだけ居る → `unknown_kind`／起こしたばかりのアプリの端末・`hosts.unlisted` → `not_listed_yet`／地図の `by_sid` にだけ居る（地図が別の一覧で行を見た＝照会のずれ）→ `query`／起動中の証人（`starting`）→ `starting_elsewhere`／自分が閉じた子（`stopping`）→ `stopping`／生きた登録簿（`registry`）→ `registry_only`／裏のセッション（`bg`）→ `bg_live`／ps の木が無い・地図が引けない（`hosts.ok` が偽＝止め札の間も）→ `query`／sid の取れない知らない種類の行がある回 → `unknown_kind`／どれでもなければ **`free`** |
| Codex | sid は `cx-<スレッド>` かスレッド。一覧の行の代わりに書き手の印の持ち主（`locks.holders`）: 印の読みの失敗 → `query`／持ち主 2 本 → `dup`／1 本: codex の端末（子かその端末の中）→ `here`・アプリの端末の中 → `app_shell`・ほか → `elsewhere/<where_label>`（`exec` など）／0 本: 起こしたばかりの端末 → `not_listed_yet`・木が無い → `query`・起動中（`resume`・`fork`・`exec resume` より後ろの語）→ `starting_elsewhere`・`stopping`・どれでもなければ `free`。印を持たない Codex のプロセスは見ない（R2-3） |

証拠の数（I2）: `here`＝行の pid が端末の子（か包みの中の書き手）＋その Popen が照会の前後で生きている／`hosted`＝`own`＋`in_ledger`／`free`＝一覧に
行が無い（照会は成功・形も契約どおり）＋ps の木に起動中のプロセスも一覧に載らない候補も無い（＋読めれば登録簿・裏のセッション・地図）。止める証拠は 1 つで
足りる。別プロセスの呼び方（`terms=()`・`hosts=None`）では `here`・`hosted` を返さない。時刻・cwd・名前は持ち主の決め手に使わない（`now` は候補の若さだけ＝
`tests/test_identity_rules.py` が AST で見る）。

**口** `GET /api/term/verdict?kind=claude|codex&session=<会話の id>`（`office_server.term_verdict`・loopback＋`X-Office-Local`＝do_GET の端末の門）:
- 鍵は `kind`・`session` の 2 つだけ（各 1 回・空でない・128 字まで・会話の id は `[A-Za-z0-9_-]{1,64}`）＝ほかは 400（`bad_query`・`bad_kind`・`bad_session`）。
- 返す形は `{answer, action, termId, where, status, reason, ageSec}` だけ（**pid・argv・cwd・地図の鍵〔サーバーの pid を含む〕を返さない**）。`action` は
  S2b-1 ではいつも `none`（`resume` は S2b-2・`replace`／`fork` は S3）。`termId` は `here` のときだけ・`where` は `elsewhere` のときだけ・`reason` は
  `unknown` のときだけ・`ageSec`＝使った観測（一覧・印・地図）の一番古い照会の開始からの秒。読み手が例外を出した回は 200 の `unknown/query`。
- 要求のたびに取り直す（I7）: 一覧は `read_live(newer_than=要求の時刻)`（上限 `TERM_VERDICT_TIMEOUT` 3 秒）・地図も `office_hosts.snapshot(newer_than=同じ時刻)`
  （一覧は同じ照会を使い回す＝claude agents は 1 回）・ps の木 1 回・登録簿は `read_registry_live`・裏は `bg_live_sids`・閉じている途中は
  `office_pty.stopping_sessions`・端末の控えは `office_pty.term_views`（全種類の生きた端末）と `owned_pids`。`here` は照会の後にもう一度端末を見て、
  子が替わっていれば `unknown/query`（挟み撃ちの後ろ側）。
- `office_json` と中継に載せない・ファイルに書かない（`tests/test_term_verdict.py` が鍵の集合とファイルの一覧で見る）。

**読み手**: 書き手の印 `source_codex.read_locks(home, thread_ids, pids=None, timeout=1.5)`（5 節の lsof の実物の形・`/usr/sbin/lsof -nP -w -F pcn0 --`・
最小の環境・存在する印だけを実の道筋で渡す〔「無い」は `os.stat` の `FileNotFoundError`・`NotADirectoryError` だけ＝親のフォルダのアクセス拒否などは
`error`＝読めていない〕・0 と 1 は正常・標準エラーは `stderr`＝読めていない・`bad_id`・`too_many`・時間切れ）・起動中の証人と
生きた登録簿（3 節）・裏のセッション `source_claude_bg.bg_live_sids(home, tree, now)`（roster の worker＝pid が木に居て `procStart` が ps の `lstart` と
秒まで一致〔読めない起動時刻は止める側〕・jobs の state が `working` で更新が `BG_WORKING_FRESH`〔240 秒〕以内・`parse_roster(starts=True)` だけが
`procStart` を写す＝既定の読みは今のまま）・閉じている途中の会話（本人が閉じて子をまだ回収していない端末と、見張りが閉じている途中の端末）。

**U15（2026-11-27・CLI 2.1.321・依頼元が実物で 3 回・結果の正本は計画の作業フォルダの `U15.result.json`・`U15-tree.result.json`）**: 生きている
裏の会話の行は pid を持つ（起こして 0.1〜1.2 秒から `claude stop` まで・state が `done`／`blocked` でも）＝`elsewhere/bg`。起こした直後の約 1 秒だけ
行に pid が無く state `working`＝その間は roster の worker と jobs の `working`（更新 1 秒以内）が同じ sid を指す＝`unknown/bg_live`。`claude stop` の後は
行に pid が無く state `done`・roster から worker が消え・jobs は `done` のまま古くなる＝veto は外れて `free`（`claude rm` で行も消える）。木は 3 節と
4 節の `bg` の行のとおり。roster の `procStart`・`replProcStart` は UTC の lstart の綴り（`PS_ENV` で読んだ ps と一致・現地時刻の ps とは 9 時間ずれる）。
試験は `tests/_live_recorded.py` の `bg_session`（記録された形・引数は旗の名前とサブコマンドだけ）。

**画面**（明るい画面・`ui/app/place.js`＋純関数 `ui/core/place.js`＋言葉 `ui/hud/strings.js` の `place_*`）:
- 見出しの札（`#app-place`）: `here`＝アプリの端末・`hosted`＝アプリの窓（型 A）・`elsewhere`＝tmux の窓・Zed など（`gui`）・部屋の子・裏・Codex の自動実行・
  アプリのシェル・見慣れない場所。`unknown` は札なし（場所が分からない）。
- 1 行（`#app-place-line`）＝言い方（計画 3.3.3 の 5 つ＝待てば通る・別の所で動いている・確かめられない・設定・版で閉じている・数の上限）＋理由＋次の一手 1 つ。
  `here`・`hosted` は 1 行を出さない（外で動いていない）。
- 取るのは選んだ Claude の会話だけ（Codex・Bot・OpenClaw・会話の鍵 `pty:<id>` は取らない＝Codex の札は U6 の後）・画面が見えている間だけ・5 秒おき
  （毎秒のループ・選び直したらすぐ）・**同時に 1 本**（選び直しは世代を進めて走っている取り寄せの答えを捨てるだけ＝走っている印は終わるまで立てたまま・
  終わった後の次の毎秒で今の選びを取る）。固定時刻とデモの頁は取らない（既定の golden は変わらない）。
- **取れない（通信の失敗）・断られた（403 など）・読めない答えは札も 1 行も出さない**（拒否は判定だけ・表示は保つ＝送信欄はそのまま）。
- **R2-7（「閉じた」）**: 選んでいた会話が一覧から消えたとき、結んだ端末が生きていれば今までどおり鍵 `pty:<id>`。無ければ、札を取れる会話（Claude・
  固定時刻でもデモでもない）は最後の姿（待ち・問いを外した写し＝`state.left`）で選びを保つ。写しは作業中・サブエージェントを持たない（一覧の外の
  会話の今の状態は画面から見えない＝見出しの「作業中 · 経過」と作業ビューの考え中・経過を出さない・最後の文と記録はそのまま）。「閉じた」と言い送信欄と
  「ターミナルを前へ」と見出しの状態の札（`#app-state`）を隠すのは
  **一覧に無い かつ サーバーが `free`** のときだけ（一覧にある `free`・一覧に無い `elsewhere`・取れない答えでは隠さない）。一覧に戻れば写しを外す。
  本人が別の会話を選べば写しは消える。ja の「閉じた」は M3 の語・「終わった」はボスの鍵だけ（`ui/core/boss.test.js`・`ui/core/place.test.js`）。

**残る形・分からない所**: ① 一覧に載らない候補（`claude --resume` の選び口を 15 秒より長く開いている・`claude config` など）が 1 本でもある間は、
どの会話の判定も `unknown/query`＝札が消えて「確かめられない」の 1 行になる（止める側・本番でどれだけ起きるかは診断の「候補に止められた回」で見る）。
② 地図が引けない間（止め札 `office_tmux_off` を含む）は `free` と言わない＝「閉じた」が出ない。③ 登録簿のフォルダが無い版は veto を使わない。
④ 起動中の証人は args の先頭 400 字だけを見る。⑤ Codex の札は出さない・Codex の端末は結ばない（pid から印を引く lsof の形は採取が無い）。
⑥ 判定の口は要求のたびに `claude agents --json` を 1 回起こす（画面は選んだ会話を見えている間 5 秒おき）。⑦ 実物の通し（本人の tmux の会話が
`elsewhere/tmux`・Zed 直が `elsewhere/gui`・部屋の子が `elsewhere/room`・画面に「tmux の窓。/model → s」）は依頼元が本番で確かめる（この段は偽の読み手と
記録された形だけで試した）。⑧ `codex fork A` は新しいスレッド B の書き手になった後も引数に A が残る＝A を照会するたびに `unknown/starting_elsewhere`
（その fork が終わるまで A は再開できると言わない・止める側）。fork の行き先（B）を書き手の印から引く形は U6 で直す。

**門**: `tests/test_session_identity.py`（`VerdictMatrixTest`＝3.1.8 の全分岐・`WitnessTest`＝`test_bg_live_blocks_free` と U15 の veto・`HostedTest`＝6 通りと
のぞき窓と別プロセスの呼び方・`CodexVerdictTest`＝4 分岐ほか・`ReviewTableTest`＝`test_unlisted_new_term_is_never_owner_of_other_session`・
`test_liveness_ignores_display_state`・`test_unrelated_codex_processes_do_not_block`）・`tests/test_term_verdict.py`（登録簿・印の lsof の形・裏の veto・
閉じている途中・口）・`tests/test_live_contract.py`（裏の会話のプロセスを数えない・記録された形）・`tests/test_identity_rules.py`（判定の関数の AST）・
`ui/core/place.test.js`・`tests/app_smoke.py --only-place`（札・1 行・取れない答え・照会は同時に 1 本・Codex・R2-7 と写しの動いている印・見えていない間・
5 秒おき・固定時刻）・`tests/test_fixture_anonymity.py`（匿名化が裏の会話のサブコマンドを残す）・
変異の表 `tests/mutations/r144_m3_s2b1.json`（`python3 tools/mutation_check.py <表> --json <リポジトリの外>`）。
