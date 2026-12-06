# 置き場の地図（`server/office_hosts.py`）— 契約

動いている会話（一覧の読み手 `read_live` の行）と tmux の pane を **pid の親子だけ**で結ぶ、読み取りだけの地図（R142-S3a）。
［ターミナルを前へ］を tmux の窓で動かす材料と、後の段（のぞき窓・アプリ専用の tmux・場所の札・判定の `hosted`）の土台。
持ち主の決め方の掟（I1〜I8）は `docs/session-identity.md`。この文書は地図の形と守る線の正本。

## 1. 形

```
snapshot(max_age=None, newer_than=None) -> Hosts(ok, at, by_sid:{sid: HostRow}, unlisted:{sid: key}, stale)
resolve_host(session, newer_than=None)   -> Hosts（その 1 会話の分だけ・同じ形）
HostRow = (kind, key, sock, own, in_ledger, win, pane, size)
```

| 欄 | 意味 |
|---|---|
| `ok` | この回の照会（一覧・ps・ソケットの列挙・各ソケットの `list-panes`）が全部読めた・止め札が無い・要る tmux が見つかった |
| `at` | 地図の時刻＝**使った観測（一覧・ps・tmux）のうち一番古い時刻**（monotonic）。使い回した古い一覧で作った地図は、その一覧の照会の開始時刻まで下がる＝`newer_than` で新しいと見なさない |
| `by_sid` | 一覧の行ごとの `HostRow`（pid を持つ行は全部） |
| `unlisted` | 型 A の台帳にあり pane も在るのに、一覧の行がまだ無い会話（sid は台帳の「起こした時の sessionId」）。`by_sid` には出ない。理由コード `pending`（届いていない指示）とは別物。その pane のソケット（かソケットのフォルダ）を確かめられない回は、最後に確かめた時刻から 300 秒まで残して `stale` に入れ、過ぎたら外す |
| `stale` | この回に確かめられなかった会話の sid の集合（最後の値〔確かめた時刻から 300 秒まで〕を見せているか、窓が分からない・確かめられない `unlisted` も入る）。一覧の形が破れた回（`bad_row`）に出なかった前回の行、tmux の実体が使えない回の前回の対応、登録簿の sid が一覧と食い違う会話（`switching`）も入る |
| `kind` | 場所の札＝`session_identity.where_label` の結果のまま（`tmux`・`gui`・`room`・`bg`・`exec`・`app_shell`・`other`）。分類を 2 本にしない |
| `key` | 会話の鍵（下の 2 節）。その会話だけの pane に結べないときは `None` |
| `sock` | ソケットの名前・`own`＝型 A（アプリ専用・名前 `aioffice`）のソケットの pane・`in_ledger`＝鍵が型 A の台帳にある |
| `win`・`pane`・`size` | 窓（`@N`）・pane（`%N`）・窓の (桁, 行) |

`max_age`・`newer_than` の意味は一覧の読み手と同じ: 表示は `max_age`（その秒数以内の地図を使い回す）・判定と行動の前の確かめは
`newer_than`（その時刻以降に始めた照会だけ＝使い回さない）。どちらも無ければ呼んだ時刻以降に引き直す。照会は single-flight（同時に 1 本）。
一覧の読み手にも同じ `max_age`・`newer_than` を渡す（会話の行も同じ鮮度で引く）。鮮度はいつも地図の時刻 `at` で見る（キャッシュの判定も、
走っている照会を待った後の判定も＝照会の開始時刻では受け取らない）。

会話ごとの理由（`GET /api/hosts` の `reason`・閉じた語）:

| 語 | 意味 |
|---|---|
| `""` | その会話だけの pane がある |
| `room` | Remote Control の部屋の子（自分の画面が無い＝部屋の pane に結ばない） |
| `not_tmux` | tmux の外（エディタ直・裏・自動実行・アプリの端末など） |
| `no_proc` | 一覧の pid が ps の木に居ない |
| `no_pane` | tmux の中なのに、見えるソケットにその pane が無い |
| `shared` | 1 つの pane を使う会話が 2 本以上（数えるのは pane を使う pid＝dup・使い回し・替わりかけの行も 1 本に数える）・同じ pid の pane が 2 つのソケットに出た（取り違えない＝鍵を付けない・［ターミナルを前へ］は断る） |
| `panes` | 窓に pane が 2 枚以上＝分割窓（鍵は付く・［ターミナルを前へ］は窓を選ぶ＝その窓に会話の pane が見える・pane は選ばない） |
| `hidden` | 分割窓でほかの pane が拡大表示中（`window_zoomed_flag` が 1 で、この pane が `pane_active` でない）＝この会話の pane は画面に見えない（鍵は付く・［ターミナルを前へ］は拡大も選んでいる pane も変えずに断る） |
| `reused` | 登録簿の `procStart` と ps の `lstart` が違う＝pid が別のプロセスへ回った |
| `switching` | 登録簿に有効な sid があって一覧の sid と違う＝その pid の会話が替わる途中（`/clear` の直後など）＝鍵を付けず、この回は確かめられない（`stale`） |
| `dup` | 同じ sid の行が 2 本 |
| `query` | そのソケットを確かめられず、最後の値も無い（`stale` に入る） |
| `off` | 止め札 `~/.claude/office_tmux_off` がある（tmux へ何も出さない） |
| `no_tmux` | tmux の実体が見つからず、前回の対応も無い（前回の対応があれば期限まで `stale` で残す） |

## 2. 会話の鍵

`tmux:<ソケットの名前>:<サーバーの pid>:<サーバーの起動時刻>:<pane id>`（アプリの端末は `pty:<端末 id>`＝計画の正本の語）。
pane の番号はサーバーごとに 0 から数え直す（同じ `%0` が 2 つのソケットに在る）ので、ソケットの名前とサーバーの pid と起動時刻を入れる。
サーバーが落ちて立て直されると、同じ `%N` でも鍵が変わる（台帳の古い鍵は `in_ledger` にも `unlisted` にもならない）。
`/clear` は pid も pane も同じで sessionId だけ替わる＝次の照会で `by_sid` の鍵は同じ pane に付いて行く。

## 3. 結び方（読むだけ）

- 一覧の行の pid の札（`where_label`）が `tmux` のときだけ、pid から親を 14 段までたどり、生きている pane の `pane_pid` に当てる
  （終わった pane は結ばない＝その pid は別のプロセスへ回りうる）。同じ pane が 2 つのセッションに載っていれば、人が開いている方を代表にする。
- 鍵を出せるか（dup・使い回し・替わりかけでない）と、その pid が pane を使っているかは分けて数える＝pane を使う pid が 2 本なら共有。
- 登録簿（`<pid>.json`）は `procStart`（pid の使い回し）と `sessionId`（替わりかけ）の両方を見る。
- 時刻・cwd・名前の近さでは結ばない（I1）。他プロセスの環境は読まない。ps の引数とセッションの名前はメモリの中だけ（API とログに出さない）。
- ps は `source_procs.read_tree`・一覧は `source_claude_bg.read_live`（実体の道筋と環境は呼び手が渡す＝常駐の `_agents_reader`）・
  登録簿は `source_procs.read_registry`（`procStart` で pid の使い回しを見る）。`claude agents` を自分で起こさない。

## 4. ソケットと tmux の実体

- 置き場: `OFFICE_TMUX_DIR`（試験の注入口）＞ `$TMUX_TMPDIR/tmux-<uid>` ＞ `/tmp/tmux-<uid>`。**`OFFICE_HOME` を差した試験・dev で
  `OFFICE_TMUX_DIR` が無ければ見ない**（本物の tmux に触れない）。
- フォルダを列挙し、自分の持ち物のソケットにだけ connect して生死を見る（名前は `[A-Za-z0-9._-]`）。答えは 3 つに分ける:
  `alive`（つながった）・`gone`（無い・断られた＝ECONNREFUSED・ENOENT＝照会しない）・`unknown`（時間切れ・権限の誤り・ほか＝判断できない）。
  `unknown` は**そのソケットの照会の失敗**（前回まで見えていた窓の対応を黙って失わない＝その会話は最後の値を `stale` で）。
  列挙の後の `lstat` も同じ: 消えた（ENOENT）は無い・権限や入出力の誤りは判断できない（照会の失敗）。
- tmux の実体が使えない回（`no_tmux`）も、台帳の pane・tmux の会話を確かめるのに tmux が要るなら照会の失敗＝前回の対応を期限まで残す。
- 生きたソケットごとに `list-panes -a` を 1 回。**締切は探索の頭から 1 本**（合計 3 秒）で、各 connect には「残り」と 0.2 秒の短い方、
  各 tmux の子には「残り」と 1 秒の短い方を渡す。締切を過ぎて確かめられなかった分と、形の違う出力は照会の失敗。
  サーバーの `#{pid}`・`#{start_time}` を出さない古い tmux も照会の失敗になる（tmux の下限の版は R142-P9 で決める・3.8 で確かめた）。
- 実体: `OFFICE_TMUX_BIN`（試験の注入口）＞ 設定 `tmuxBin`（`office_config.json`・絶対の道筋・使えなければ別の tmux へ替えない）＞ PATH と既知の置き場。
- tmux のクライアントは `-S <ソケットの道筋>` で起こし（`-L` は使わない）、環境は最小（PATH・HOME・LANG・TERM・鍵と `TMUX` を渡さない）。

## 5. tmux の命令の許可表（この段）

| 命令 | 型 A（`aioffice`） | 本人のソケット |
|---|---|---|
| 読み取り（`list-sessions`・`has-session`・`list-panes`・`list-windows`・`list-clients`・`display-message`・`show-options`・`show-environment`） | ○ | ○ |
| `select-window -t =<セッション>:@<窓>`（本人が押した［ターミナルを前へ］だけ） | — | ○ |
| ほか全部（字を送る命令・窓の入れ替え・名前の付け替え・設定・片づけ…） | × | × |

tmux へ命令を出すのは `office_hosts._tmux` の 1 か所だけ。表の外の命令・別名・修飾の無い宛先・`-p` の無い `display-message`
（本人の画面に文が出る）・「`#(`」を含む引数（tmux の書式で命令が走る）・地図のフォルダの外のソケットは打たない（実行の時に断る）。
門= `tests/test_tmux_gate.py`（表の等号・命令の名前は `office_hosts.py` にだけ・子を起こす口は 1 か所・呼び手の閉じた集合）。
後の段が行を足すときは、計画の正本 5 節・この表・`office_hosts` の表・門を同じ commit で直す。

## 6. `GET /api/hosts`

```
{ts, ok, why:[理由], tmux:{bin, sockets:[{name, own, ok, server:{pid,start}|null, panes}]},
 hosts:{<sid>:{kind, key, sock, own, in_ledger, server:{pid,start}|null, win, pane, size:[桁,行]|null, reason, stale}},
 unlisted:{<sid>: key}, peeks:[]}
```

- この Mac の前の画面だけ（loopback＋`X-Office-Local`）。**office_json に載せない**＝中継・MCP に出ない。
- 呼ばれたときだけ引く（裏のスレッドを持たない＝画面が見ていない間は tmux への照会 0）。地図は 10 秒まで使い回す（画面は見ている間だけ 5 秒おきに引く）。
- `why` は閉じた語（`live:<一覧の理由>`・`tree`・`query`・`dir`・`many`・`off`・`no_tmux`・`busy`・`error`）。`peeks` は後の段（のぞき窓）が埋める。

## 7. 型 A の台帳（読み口だけ）

`~/.claude/office_hosts/ledger.json`（書くのは後の段の `office_host_ops` だけ・フォルダ 0700・ファイル 0600）。読み口は
`ledger_get(key)`（行の写し・無ければ `None`）と `ledger_keys()`（鍵の集合）。形:

```
{"v": 1, "windows": {"<会話の鍵>": {"sid", "place": "app"|"borrow", "project", "model", "effort", "flags": [...], "at"}}}
```

写すのは上の欄だけ（形の合う値だけ・本文・パス・環境の鍵は写さない）。無い・空・壊れている・版が違う・リンク・FIFO・自分の物でない・
1 MiB を超える台帳は空として読む（落ちない）。1 行の値が壊れていても（浮動小数に収まらない `at` など）その欄だけ既定へ戻し、
それでも写せない行はその行だけ捨てる（正常な会話を巻き込まない）。台帳に無い窓は `in_ledger` が偽（`hosted` の材料にならない）。

## 8. ［ターミナルを前へ］の tmux の枝

**出荷時は切ってある**（本人の裁定 2026-11-22）: この枝は、設定 `tmuxFocus`（`office_config.json`・⚙「［ターミナルを前へ］で tmux の窓まで切り替える（試験中）」・`GET`／`POST /api/config/host_tmux_focus`）が真のときだけ動く。切ってある間、`focus_terminal` は今までの道だけを通り、地図も引かない（tmux への照会 0）。理由＝別モデルの見直しが 2 回とも不合格（22 件直した後は未見直し）・人の tmux の窓を動かす所は「最初は切って入れ、使いながら直す」。`GET /api/hosts`（読むだけ）はこの設定に依らない。

`office_server.focus_terminal` → `_focus_tmux` → `office_hosts.focus_plan`（地図は押した時刻以降に引き直す）。上から順に見る:

0. 同じ会話へ 2 秒以内の押下は tmux へ何も出さず、**直前の試みの結果を返す**（確定した `ok` だけを成功と言う・失敗なら失敗・
   **確定していない間は「処理中」**＝成功でも失敗でもない文）。
1. **一覧の読み手がそもそも無い・止めてある**（`OFFICE_AGENTS_CLI=0`・実体が無い）と子を起こさずに分かる回は、**ソケットも ps も
   探さずに分岐する**: 最後の地図に行がある会話は確かめられない＝断る（`stale`）・ほかは今までの道（tmux に触れない）。
   `GET /api/hosts` の列挙はこの分岐を持たない（表示のために探す）。
2. **確かめられない会話（`stale`）は断る**＝今までの道（cwd と時刻の近さの照合）へも落とさない。
3. **一覧が ok でない回（形の破れ `bad_row`・読めない）の地図からは操作の計画を作らない**＝断る（`query`。表示の行は残る）。ただし
   一覧の読み手がそもそも無い・止めてある（`disabled`・`no_cli`）回の、地図に無い会話は今までの道（tmux に触れない）。
4. **プロセスの木（ps）が無い回は分類できない**＝「行が無い」と分けて断る（`query`・今までの道へ落とさない）。
5. 札が `tmux` でない会話・止め札・tmux が無い → 今までの道（Terminal はタブ）。部屋の子は「画面はありません」と断る。
6. **窓を選べる条件**: 鍵（`key`）がある・理由が `""` か `panes`（分割窓は窓を選ぶ・pane は選ばない）・型 A でない。
   **鍵の無い会話（`shared`＝1 つの pane を使う会話が 2 本など）には前面化も `select-window` もしない**（理由の語に依らず鍵で決める）。
   **ほかの pane が拡大表示中で隠れた pane（`hidden`）は、拡大も選んでいる pane も変えずに断る**。
7. そのソケットの `list-clients` から、その窓が載っているセッション（link された窓は全部が候補）のどれかを開いていて、端末のアプリ
   （`.app`）が分かるクライアントのうち最後に動いた物を選び、そのセッションを宛先にする（`=<セッション>:@<窓>`）。居なければ断る。
   **選んだクライアントの pid と tty を計画に持つ**。
8. アプリを前面へ（Terminal はその tty のタブまで）。**前に出たと確かめられたときだけ**先へ進む＝終了コード 0、Terminal で tty を
   指したときはタブが見つかった印（osascript が `ok` を返す）。確かめられなければ窓を切り替えずに断る（今までの道の答えは変えない）。
9. **打つ直前に読み取り**で確かめる: `list-panes -t =<セッション>:@<窓>` で同じサーバー（pid と起動時刻）・同じ窓に同じ pane が在って
   隠れていないこと、`list-clients` で**選んだクライアント（pid と tty）がまだ同じセッションを開いている**こと。どれか違えば打たずに断る
   （`changed`＝前面化を待つ間にサーバーが立て直されても・端末が離れたり別のセッションへ移っても、別の窓を選ばない）。合えば
   `select-window -t =<セッション>:@<窓>` を 1 回だけ。POST は Origin 必須（`_STRICT_POST` の `/api/terminal/`）。

## 9. 試験

`tests/test_office_hosts.py`（地図の形・鍵・台帳・鮮度・API・読むだけ・本物の tmux の使い捨てのソケット）・`tests/test_terminal_focus.py`
（tmux の枝・間引き・断り・Origin）・`tests/test_tmux_gate.py`（許可表と呼び手）。道具は `tests/tmux_fixture.py`
（偽の tmux＝命令を記録するだけ・一時フォルダのソケット・使い捨ての本物の tmux＝`-S` だけ）。
注入口: `OFFICE_TMUX_DIR`・`OFFICE_TMUX_BIN`・`OFFICE_FAKE_FRONT`（前面化を印のファイルへ）。本番の plist には入れない。
