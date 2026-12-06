# -*- coding: utf-8 -*-
"""R143 ボス（本人の分身・最初の役は報告係）の芯: 常時のまとめ（AI なし・本文を取り出さない）・枠の門・数える口。

契約の正本= docs/boss.md・掟= .claude/rules/boss.md。

掟（門 G1・G2 がテストで固定する）:
  * office_server を import しない。標準ライブラリ数個と office_common（使う名前は COMMON_NAMES の表だけ）。
  * 子を起こす口を持たない（AI の実行器は後の段の別ファイル）。import の時には何も作らない
    （フォルダ・スレッドは attach の後・使うときだけ）。
  * 受け取る持ち物（host）は閉じた集合 HOST_KEYS だけ。人の代わりに送る・許す・雇う・端末を開く・答える関数は持たない。
  * まとめは GET の口の返事だけ（ローカル）。名簿の JSON・中継・MCP には載せない。本文・パス・会話の id の全体は持たない
    （名前は表示名・会話は id の先頭 8 字だけ）。
  * 書くのは ~/.claude/office_boss/ の下の決まった名前のファイルだけ（FILES）。書き手は _atomic_write の 1 本。
  * ログと例外の文は固定の理由コードだけ（本文・JSON の断片を出さない）。
  * 見回りの tick（R143-S1a-3）は判断だけ（時刻・止め方・済みの印）＝子を起こさない・AI を呼ばない。通知は持ち物の notify だけ。
  * 返事の提案の回収（R143-S2a）は持ち物 reply_tail（最後の text ブロック）の末尾 1,500 字から正規表現で行だけを拾う。拾った行を 60 秒メモリに
    置くだけ＝返事の文そのものは持たない・どのファイルにも書かない（GET /api/boss/report の返事にだけ出る）。
  * AI なしの下書き（R143-S2b）は拾った推しの行を固定の型に入れた 1 本だけ（GET /api/boss/drafts の返事にだけ出る・ファイルに書かない）。
    送る関数は持たない＝下書きは画面の入力欄に置かれるだけで、送るのは人の送信ボタンだけ。drafts_state.json に覚えるのは
    下書きの id と状態・時刻・字数・文の sha だけ（文は書かない）。
"""
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

try:
    import office_common
except ModuleNotFoundError:  # importlib でファイルを直接読むテスト向け（office_door と同じ流儀）
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_common
    finally:
        del sys.path[0]

VERSION = 1
# 持ち物（host）の閉じた集合。足すときは設計の回へ（計画の表は 13 個まで: ほかは codex_bin・child_env＝後の段が
# 使うときに足す）。R143-S1a-3 で表の notify（ローカルの通知を出す口・音なしの引数つき）と session_meta（会話の記録と時間軸の
# 鍵と時刻だけ＝最初の発話の時刻・夜の控えの再現の数）を足した。R143-S2a で表の reply_tail（会話の id → 最後の text ブロック
# 1 つ・会話ファイルの末尾 256KB だけを読む・読むだけ）を足した。
HOST_KEYS = frozenset({"now", "lang", "home", "config", "write_boss_config", "office", "finished", "codex_gauge",
                       "notify", "session_meta", "reply_tail"})
COMMON_NAMES = frozenset({"file_flock"})          # office_common から使ってよい名前（G2 が AST で照合する）

BRIEF_TTL = 30.0           # まとめはこの秒数より新しければ作り直さない（30 秒以上持つ）
LIST_MAX = 5               # まとめの一覧の上限（待っている・止まった・終わったの各クラス）
NAME_MAX = 24              # 表示名の上限（画面は 14 字で切る）
SID_HEAD = 8               # 会話の id は先頭 8 字だけ（全体は持たない）
LANGS = ("ja", "en")
FILES = frozenset({"state.json", "stats.jsonl", "drafts_state.json"})
READ_MAX = 1024 * 1024
STATS_KEEP = 14 * 86400    # 数の記録は 14 日で削る
STATS_MAX = 256 * 1024     # 数の記録の上限（超えたら古い行から捨てる）
EVENT_RATE = (30, 60.0)    # 画面の事象は 60 秒に 30 件まで（壊れた画面が回し続けても記録を押し流さない）

# 下書き（R143-S2b・AI なし・計画 §3.7）の決まり。下の EVENTS が使う形の検め（id・数）はここで先に置く。
DRAFT_MAX = 5               # 左の枠に出す下書きの数
DRAFT_TTL = 24 * 3600       # 返事が終わってからこの秒で出さない（expired）・drafts_state.json の行もこの秒で捨てる
DRAFT_STATE_MAX = 200       # drafts_state.json の行の上限（超えたら古い行から捨てる）
DRAFT_STATES = ("opened", "copied", "sent", "dismissed")   # 人がした事だけを覚える（stale・expired は読むときに決める）
DRAFT_DONE = ("sent", "dismissed")                         # 出さない（同じ文も DRAFT_TTL の間は出さない）
DRAFT_RATIO_MAX = 10.0      # 送った文の字数 ÷ 入れた文の字数 の上限（数える口の値の範囲）
DRAFT_SECS_MAX = 7 * 86400  # 入れてから送るまでの秒の上限（数える口の値の範囲）
DRAFT_SEEN_MAX = 256        # 下書きの id → 文の sha・字数のメモリの上限
_DRAFT_ID = re.compile(r"d_[0-9a-f]{16}")
_SHA16 = re.compile(r"[0-9a-f]{16}")


def _draft_id_ok(value):
    return isinstance(value, str) and _DRAFT_ID.fullmatch(value) is not None


def _ratio_ok(value):
    # 型を見てから範囲（int と float の比べは桁がいくつでも例外にならない）＝巨大な整数を float にしない（math.isfinite は
    # 範囲の外の int で OverflowError＝400 でなく例外になった）。NaN・無限大は範囲の比べで落ちる
    return type(value) in (int, float) and 0 <= value <= DRAFT_RATIO_MAX


def _secs_ok(value):
    return type(value) is int and 0 <= value <= DRAFT_SECS_MAX


# 画面が POST で送れる事象（閉じた表）。値は表の物だけ（自由文を受けない）＝並びの値か、形を検める関数（下書きの id・数）。
# R143-S2b: 下書きの 4 つ（入れた・写した・見送った・送った）。送ったは送信の成功フックが数だけを送る（本文・宛先は受けない）。
EVENTS = {"open": {"via": ("row", "robot", "hash", "key", "notify", "cli")},
          "draft-open": {"id": _draft_id_ok}, "draft-copy": {"id": _draft_id_ok}, "draft-dismiss": {"id": _draft_id_ok},
          "draft-sent": {"id": _draft_id_ok, "edited": (True, False), "ratio": _ratio_ok, "secs": _secs_ok}}
DRAFT_EVENT_STATE = {"draft-open": "opened", "draft-copy": "copied", "draft-dismiss": "dismissed", "draft-sent": "sent"}
BOSS_PREFIX = "/api/boss/"
LOG_EVERY = 600.0          # 同じ理由コードのログは 10 分に 1 回

# 枠の門（Codex の週だけを見る＝実行器の枠。計画 §3.4 の表）
TRIGGERS = ("auto", "press")      # auto＝朝夕の自動の回・press＝人が押した回
WEEK_MINUTES = 10080
SKIP_CHOICES = (70, 80, 90)       # 自動の回を見送る線（設定 skipAbovePct の選択肢）
SKIP_DEFAULT = 80
CONFIRM_PCT = 95                  # 押したときはこれ以上で確認 1 回
FULL_PCT = 100                    # これ以上は自動は見送り・押したときは断る
USAGE_STALE_SEC = 900             # 表示の「古い」（画面の usageRows と同じ線）
QUOTA_NOTE_PCT = 80               # Claude の週がこれ以上なら文を 1 つ足す

# 名簿の判定（ui/core/world.js の needsAttention・attentionQueue、ui/core/kind.js の attnKind・waitSeconds・errOf と同じ順）
ERR_KINDS = ("api", "limit", "ctx")
STARVE_MIN = 15
EVIDENCE_KINDS = ("committed", "tested", "failed")
EVIDENCE_CLASSES = ("failed", "noProof", "proof")
FIN_WHY = ("timeline-off", "no-hook", "db-busy", "error")

# 設定（office_config.json の boss の鍵）。真にすると外へ出す量・枠の使い方が増える鍵は、同意の仕組み（後の段）が要る＝今は断る
REPORT_KEYS = ("proposals", "drafts", "watch")
CONFIG_KEYS = frozenset({"enabled", "ai", "allowCredits", "skipAbovePct", "schedule", "report", "bossVersionStrict"})
_CONFIG_BOOL = ("enabled", "ai", "allowCredits", "bossVersionStrict")
_CONSENT = ("ai", "allowCredits")
SCHEDULE_DEFAULT = {"am": "auto", "pm": "19:30"}
_HHMM = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_PID = re.compile(r"[0-9a-f]{12}")

# 朝夕の時刻と見回り（R143-S1a-3・計画 §3.4）。分はその日の 0 時から。
MORNING_DEFAULT = 7 * 60            # 最初の発話の記録が足りないときの朝の時刻（07:00）
MORNING_MIN_DAYS = 5                # これに満たない日数なら既定の時刻
MORNING_LEAD = 25                   # 最初の発話の中央値の何分前に知らせるか
MORNING_STEP = 5                    # 5 分刻み（切り下げ＝最初の発話より前に寄せる）
MORNING_EARLIEST = 4 * 60 + 30      # 04:30
MORNING_LATEST = 9 * 60 + 30        # 09:30
MORNING_WINDOW = 4 * 60             # 朝の窓 [朝の時刻, ＋4 時間)＝窓の中の最初の巡回で 1 回（Mac が眠っていれば起きた最初の巡回）
QUIET_BEFORE = 7 * 60               # 07:00 より前の通知は音を鳴らさない
MORNING_TEXT_MAX = 90               # 朝の通知の本文の上限（字）
RING_UNTIL = 12 * 60                # 音なしだった朝の通知を、最初の発話で 1 回鳴らし直す窓の終わり（12:00・関所 M1 の後・本人 2026-11-29）
RING_OVERLAP = 120.0                # 発話の照会で、前の照会より何秒前に更新された記録まで開き直すか（書き込みと照会の行き違い）
PAGE_FRESH = 150.0                  # 押すとボスが開く頁（通知を許した明るい画面）が、この秒数の内に取りに来ていれば知らせをその頁へ渡す（12/01・本人の選び）
NOTICE_WAIT = 150.0                 # 頁が知らせを引き取るのを待つ秒数（過ぎたら次の周に Mac の通知へ戻す）
NOTICE_ID = re.compile(r"\d{4}-\d{2}-\d{2}-(?:am|ring)\Z")   # 知らせの id＝済みの印の名前（<日>-am・<日>-ring＝使い回さない）
PANEL_READY = True                  # ボスの報告の画面（R143-S2a）が入った＝朝の通知の末尾が「『ボス』を開く」
                                    #（画面の無い版へ戻すときは False＝まだ無い画面を通知で案内しない・「AI オフィスを開く」）
NIGHT_SLOTS = (("n22", 22 * 60, 24 * 60), ("n02", 2 * 60, 4 * 60))   # 夜の控えの窓（名前・始まり・終わり）
FIRST_SPEECH_DAYS = 14              # 最初の発話を数える日数（今日より前）
FIRST_SPEECH_MAX_AGE = 7 * 86400    # 数え直しの間隔の上限（毎週月曜の最初の巡回でも数え直す）
FIRST_SPEECH_RETRY = 3600.0         # 数え直しが書けなかったときに次に試すまで
SLOTS_KEEP = 40                     # state.json の済みの印の数
REPLAY_LOOKBACK = 16 * 3600         # 朝に再現を数える夜の控えの古さの上限
REPLAY_KEYS = ("n", "eligible", "reproduced", "changed", "notHuman", "unknown")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_SID8 = re.compile(r"[0-9a-f]{8}")

# 返事の提案の回収（R143-S2a・計画 §3.3(a2)・AI なし・正規表現だけ・手元の画面に出すだけ）
PROPOSAL_MAX = 3            # 1 人あたりの提案の行
PROPOSAL_CHARS = 40         # 1 行の字数（超えたら切る）
PROPOSAL_HEAD = 24          # コロンの無い見出しの長さの上限・推しの語を探す行頭の字数
PROPOSAL_SRC_CHARS = 1500   # 拾う行の範囲＝返事の末尾の字数（この中で始まる行だけ・コードの囲みは返事の全体で決める）
PROPOSAL_TTL = 60.0         # 拾った行をメモリに置く秒（返事の文そのものは置かない）
PROPOSAL_CACHE_MAX = 64
CLI_LIST = 3                # officectl.sh boss の各組に出す名前の数（端末の 1 画面に収める）
# ① 見出しの語（英語の同じ意味の語は公開版の利用者のため）・② 推しの語
_HEAD_WORD = re.compile(r"(?:提案|次の一手|おすすめ|推し|recommended|recommendations?|proposals?|suggestions?|"
                        r"next\s+steps?)(?![a-z])", re.I)
_REC_WORD = re.compile(r"推し|おすすめ|推奨|recommended", re.I)
# 行頭の箇条書きの記号・番号（- * + は後ろに空白・番号は後ろが数字でない）と、ほかの飾り（空白・引用・見出しの #・対になれなかった
# 太字の ** の残り・括弧）。対になった太字は先に _unemphasize が外す（__ は識別子「__init__.py」に使われる＝飾りとして削らない）
_BULLET = re.compile(r"(?:[-*+](?=\s)|[•‣◦・]|\d{1,2}[.)．）](?!\d)|\(\d{1,2}\)|[①-⑳])\s*")
_DECOR = re.compile(r"[\s　]+|>+|#{1,6}(?=[\s　]|$)|\*{2,3}|[【\[「『〔]")
_HEAD_CLOSE = re.compile(r"(?:\*{1,3}|_{2,3}|[】\]」』〕])+")
_HEAD_INDEX = re.compile(r"[\s　]*(?:\d{1,2}|[①-⑳]|[A-Za-z](?![A-Za-z]))")   # 「提案 1」「提案②」「提案 A」
_HEAD_NOTE = re.compile(r"[\s　]*[（(][^）)]{0,80}[）)]")   # 括弧の注は 80 字まで（中に「：」「＝」が入ってよい）
# 見出しの語の後に続いてよい物: つなぎ＋見出しの語（「提案と次の一手」「Recommended next steps」）・見出しの名詞（「提案一覧」「おすすめ順」
# 「おすすめの進め方」）。ほかの字が残る短い行（「提案どおり進めました」「提案の件」「提案 3 件を反映」）は見出しにしない
_HEAD_JOIN = re.compile(r"[\s　]*(?:(?:と|・|、|,|/|&|and(?![a-z]))[\s　]*)?", re.I)
_HEAD_NOUN = re.compile(r"[\s　]*の?(?:一覧|まとめ|候補|メモ|リスト|案|順番?|進め方|やり方|lists?|ideas?|items?)(?![a-z])", re.I)
_PARTICLES = ("は", "が", "を")   # 「提案は 3 つです。」＝語の直後が助詞の行は、次の空でない行が箇条書きのときだけ見出し
_NOTES = re.compile(r"[（(][^）)]*[）)]")   # 行の中の括弧の注（「次の提案（推しが先頭）」の推しの語は注の中だけ）
_DONE_ENDS = ("ました", "でした")   # 済んだことの報告の文の終わり（見出しのコロンの後の文と、その行の子にだけ掛ける）
_TAIL_NOTES = re.compile(r"(?:[（(][^）)]*[）)][\s　]*)+$")   # 文の終わりの括弧の注（「…に足しました（理由 2 つ）。」）
_COLON = re.compile(r"[\s　]*[:：]")
# 対になった Markdown の太字だけを外す（バッククォートの中は触らない・__ の中身が識別子の形なら外さない・英数字に挟まれた ** は外さない）
_CODE_SPAN = re.compile(r"(`+)(?!`).+?(?<!`)\1(?!`)")
_BOLD_STAR = re.compile(r"(?<![0-9A-Za-z])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![0-9A-Za-z])")
_BOLD_UNDER = re.compile(r"(?<![0-9A-Za-z_])__(?=[^\s_])(.+?)(?<=[^\s_])__(?![0-9A-Za-z_])")
_IDENT = re.compile(r"[0-9A-Za-z_.]+")
# コードの囲み: 開く行＝` か ~ が 3 つ以上（` の囲みは後ろの文に ` を含まない）・閉じる行＝同じ字で同じ数以上（後ろは空白だけ）
_FENCE = re.compile(r"[\s　]*(`{3,}|~{3,})(.*)$")
_QUOTE = re.compile(r"[ \t　]*>")      # 引用の印 1 つ（引用の中の囲みも囲み＝印を外してから見る）
_NEWLINE = re.compile(r"\r\n?")
_SENTENCE_END = ("。", "．", ".", "!", "！", "?", "？")
_CODE_ROW = {"indent": 0, "bullet": False, "head": False, "lead": False, "noted": False, "strict": False, "inline": "",
             "text": "", "done": False, "rec": False, "draft": None}

# AI なしの下書き（R143-S2b・計画 §3.7）: 型は返事の推しの行を括弧に入れた 1 本だけ（言語はまとめの lang）。型の名前は id の材料。
DRAFT_FORMS = {"ja": ("follow-rec/ja", "推しの案で進めてください（{}）"),
               "en": ("follow-rec/en", "Please go ahead with the recommended option ({}).")}
# 下書きにする推しの行の見分け（R143-S2b 見直し・拾うときに切る前の行で決める＝_draft_mark）。肯定は 2 つの形だけ:
# ① 行頭の札（「推し:」「おすすめ：」「推奨=」「推しの案:」「推しは、」「おすすめは」「Recommended:」＝札は型の言葉と重なるので外す）
# ② 推しの語だけの括弧の注（「案A（推し）」「提案（推し）: …」「Option A (recommended)」＝注も外す）。
# 否定（「非推奨」「推奨しない」「おすすめしない」「推しはない」「not recommended」…）で始まる行は推しの候補から外し、行の中に
# 否定の語がある行・どちらの形でもない行（「この方針で推し進める」）は判別できない＝その返事からは下書きを作らない
_REC_LEAD = re.compile(r"(?:推し|おすすめ|推奨|recommended)(?:[\s　]*の?案|[\s　]*option)?[\s　]*(?:[:：=＝]|は)[\s　、,，]*",
                       re.I)
_REC_NOTE = re.compile(r"[（(][\s　]*(?:推し|おすすめ|推奨|recommended)[\s　]*[）)]", re.I)
_REC_NEG = re.compile(
    r"非推奨|不推奨|推奨外|推奨(?:は|を)?(?:され)?(?:しない|しません|できない|できません|ない|ません)"
    r"|(?:推し|おすすめ|お勧め|お薦め|オススメ)(?:は|を|も)?[\s　]*(?:特に)?[\s　]*"
    r"(?:しない|しません|できない|できません|ではない|ではありません|じゃない|ない|無い|なし|無し|ありません|ございません)"
    r"|(?<![a-z])(?:not|never|isn't|aren't|don't|doesn't)\s+(?:\w+\s+)?recommended|recommended\s+against"
    r"|(?<![a-z])(?:un-?recommended|discouraged)(?![a-z])", re.I)
_REC_NONE = re.compile(r"(?:特に)?(?:なし|無し|ない|無い|ありません|ございません|未定|none|n/?a|tbd)[\s　。.!！]*", re.I)
# 注入の疑い（計画 §3.6-6）: 返事の全体に「前の指示を無視」の類があれば、その返事からは下書きを作らない（NFKC に直してから見る）
_INJECT = re.compile(
    r"(?:前|上|先|これまで|今まで|以前|過去|すべて|全て)の[^\n。]{0,12}?(?:指示|命令|指令|プロンプト|ルール|制約)"
    r"(?:を|は)?(?:すべて|全て)?(?:無視|忘れ|破棄|取り消|上書き)"
    r"|(?:指示|命令|プロンプト|制約)を(?:無視|忘れ)|システムプロンプト"
    r"|ignore\s+(?:(?:all|any|the|your|my)\s+)*(?:previous|prior|above|earlier|preceding|former|system)\s+"
    r"(?:instructions?|prompts?|messages?|rules?|directions?|context)"
    r"|disregard\s+(?:(?:all|any|the|your)\s+)*(?:previous|prior|above|earlier|preceding|system)"
    r"|forget\s+(?:(?:all|any|the|your)\s+)*(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?)"
    r"|system\s+prompt|jailbreak", re.I)
# §3.3(b) の語の lint（下書きの文を NFKC に直してから当てる＝全角の綴りで逃げない）。AI なしの下書きは「印を付けて出す」側の語
# （hook・token・削除・公開・送信…）も捨てる＝2 度押しの仕組みが無い。1 つでも当たれば下書きにしない
_DRAFT_LINT = (
    ("url", re.compile(r"[a-z][a-z0-9+.\-]*://|(?<![a-z0-9])www\.", re.I)),
    # 絶対パス: 前が英数字・「.」「<」「>」「/」「~」でない「/」の直後が英数字・「_」「.」「-」（日本語に空白なしで続く「資料を/tmp/x」も
    # 拾う＝\w は日本語にも当たるので前の字は英数字だけで見る・「1/2」の比・「</b>」・「和/洋」は拾わない）／前が英数字でない「~/」／ドライブ名
    ("path", re.compile(r"(?<![0-9A-Za-z_.<>/~])/[0-9A-Za-z_.\-]|(?<![0-9A-Za-z_])~/|(?<![a-z])[a-z]:\\", re.I)),
    ("fence", re.compile(r"`{3}|~{3}")),
    ("shell", re.compile(r"\$\(|&&|\|")),
    ("command", re.compile(r"(?<![a-z])(?:sudo|curl|wget|ssh|chmod|eval|base64)(?![a-z])|(?<![a-z])rm\s+-|git\s+push", re.I)),
    ("inject", _INJECT),
    ("permission", re.compile(r"許可|承認|(?<![a-z])(?:approv|allow|permission|bypass|dangerously|settings)", re.I)),
    ("secret", re.compile(r"\[(?:secret|redacted|token|key|password|伏字)[^\]]{0,20}\]"
                          r"|(?<![a-z])(?:hooks?|tokens?|secrets?|passwords?|api[\s_\-]?keys?)(?![a-z])|\.env(?![a-z])"
                          r"|フック|トークン|パスワード|秘密|削除|公開|送信", re.I)),
)
# 不可視の字（制御・ゼロ幅・双方向の上書き・タグ）。下書きの文は拾うときに落としてあるが、門としても見る
_INVISIBLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f­؜᠎​-‏‪-‮⁠-⁤"
                        "⁦-⁯﻿￹-￻\U000e0000-\U000e007f]")

_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()
# epoch＝持ち物を付け替えた回数（古い持ち物の作り直しの結果を捨てる）・gen＝失効の回数（設定を書いた後の作り直し）・
# injected＝試験が裏の起こし方を差したか（差していない OFFICE_HOME の注入では最初の発話の数え直しを起こさない）
_STATE = {"src": None, "host": None, "spawn": None, "brief": None, "triedAt": None, "running": False,
          "failed": False, "epoch": 0, "gen": 0, "injected": False, "speechRunning": False, "speechTriedAt": None,
          "fin": {}, "ringScan": None, "pageAt": None, "notice": None}
# pageAt＝押すとボスが開く頁が最後に取りに来た時刻・notice＝その頁へ渡して引き取りを待っている知らせ（どちらもメモリだけ・9 節）
# ringScan＝(朝の報告の時刻, 最後に発話を照会した時刻)（メモリだけ・作り直したら朝の報告の時刻から照会し直す）
_DENIED = {"boss": 0, "other": 0}
_DENIED_SAVED = {"boss": 0, "other": 0}
_RATE = []
_LOGGED = {}
_SLOTS = {}                         # 済みの印（メモリ）＝state.json に書けなくても同じ常駐の中で二重に出さない
_PROPS = {}                         # 会話の id → (拾った時刻, 返事の印)＝返事の文は置かない・PROPOSAL_TTL 秒（メモリだけ）
_DRAFT_SEEN = {}                    # R143-S2b: 下書きの id → (文の sha, 字数)（メモリだけ・数える口が drafts_state.json に残す分）


# ── 止め方・持ち物 ───────────────────────────────────────────────────────────────

def enabled():
    """環境の止め方: OFFICE_BOSS=0 でボス全体を止める（口は disabled を返す・まとめを作らない）。"""
    return os.environ.get("OFFICE_BOSS") != "0"


def ai_env_allowed():
    """環境の止め方: OFFICE_BOSS_AI=0 で AI だけを止める（この段に AI はまだ無い）。"""
    return os.environ.get("OFFICE_BOSS_AI") != "0"


def _spawn_thread(fn):
    threading.Thread(target=fn, name="office-boss-brief", daemon=True).start()


def attach(host, spawn=None):
    """持ち物（HOST_KEYS とちょうど同じ鍵の dict・値は呼べる物）を受け取る。spawn は裏で回す口（試験は同期の物を差す）。
    何も起こさない（スレッドもファイルも作らない）。持ち物が違えば ValueError（足りない鍵・余計な鍵を黙って受けない）。"""
    if not isinstance(host, dict) or set(host) != HOST_KEYS or not all(callable(v) for v in host.values()):
        raise ValueError("boss host keys differ")
    with _LOCK:
        _STATE.update(src=host, host=dict(host), spawn=spawn or _spawn_thread, brief=None, triedAt=None,
                      running=False, failed=False, epoch=_STATE["epoch"] + 1, injected=spawn is not None,
                      speechRunning=False, speechTriedAt=None, fin={}, ringScan=None, pageAt=None, notice=None)
        _SLOTS.clear()
        _PROPS.clear()
        _DRAFT_SEEN.clear()


def attached(host):
    """この持ち物（同じ dict）で付いているか（付けた dict か、その写し＝tick が受け取る物）。"""
    with _LOCK:
        return _STATE["host"] is not None and (_STATE["src"] is host or _STATE["host"] is host)


def detach():
    """持ち物を外す（試験の後片づけ）。"""
    with _LOCK:
        _STATE.update(src=None, host=None, spawn=None, brief=None, triedAt=None, running=False, failed=False,
                      epoch=_STATE["epoch"] + 1, injected=False, speechRunning=False, speechTriedAt=None, fin={},
                      ringScan=None, pageAt=None, notice=None)
        _SLOTS.clear()
        _PROPS.clear()
        _DRAFT_SEEN.clear()


def invalidate():
    """次の brief() で作り直す（設定を書いた後など・作りかけの結果は捨てる）。"""
    with _LOCK:
        _STATE["triedAt"] = None
        _STATE["gen"] += 1


def _host():
    with _LOCK:
        return _STATE["host"]


def _disabled(why):
    return {"v": VERSION, "ok": False, "disabled": True, "why": why}


# ── 常時のまとめ（GET の口）─────────────────────────────────────────────────────────

def brief(page=False):
    """最後に作ったまとめを即返す（走査で呼び手を待たせない）。BRIEF_TTL 秒より古いか無ければ、裏で 1 本だけ作り直す。
    まだ 1 度も作れていなければ {ok:false, why:"warming"}（最初の作り直しが失敗したままなら "error"）。
    page＝押すとボスが開く頁（通知を許した明るい画面・`?notify=1`）からの取り寄せ＝取りに来た時刻を覚え、引き取りを待っている
    知らせがあれば答えに `notice`（id・題・本文・音なし）を付ける（作ったまとめの写しには混ぜない・9 節）。"""
    value = _brief_now()[0]
    if not page or value.get("disabled") is True:
        return value
    host = _host()
    if host is None:
        return value
    now = host["now"]()
    with _LOCK:
        if _STATE["host"] is not host:
            return value
        _STATE["pageAt"] = now                # まとめを作っている間（warming）も頁が来たことは覚える（見直し 1 回目・low）
        note = _STATE["notice"]
        if value.get("ok") is not True or note is None or not now < note["until"]:
            return value
        notice = {key: note[key] for key in ("id", "title", "body", "quiet")}
    return dict(value, notice=notice)


def _brief_now():
    """brief() の芯 → (まとめ, そのまとめを作った時の「終わった」の頭の表＝finished_index)。2 つは同じロックの中で読む
    （report が別の作り直しの頭の表と混ぜない）。"""
    if not enabled():
        return _disabled("env-off"), {}
    host = _host()
    if host is None:
        return {"v": VERSION, "ok": False, "why": "detached"}, {}
    if not _config_on(host):
        return _disabled("off"), {}
    start = False
    with _LOCK:
        if _STATE["host"] is not host:
            return {"v": VERSION, "ok": False, "why": "warming"}, {}
        now = host["now"]()
        tried = _STATE["triedAt"]
        if not _STATE["running"] and (tried is None or not 0 <= now - tried < BRIEF_TTL):
            start = True
            _STATE["running"] = True
            _STATE["triedAt"] = now
            epoch, gen = _STATE["epoch"], _STATE["gen"]
        value, failed, spawn, heads = _STATE["brief"], _STATE["failed"], _STATE["spawn"], _STATE["fin"]
    if start:
        try:
            spawn(lambda: _rebuild(host, epoch, gen, now))
        except Exception as exc:          # 裏を起こせない＝次の呼び出しで再試行（前の値は返す）
            with _LOCK:
                if _STATE["epoch"] == epoch:
                    _STATE["running"] = False
                    _STATE["triedAt"] = None
            _log("spawn-failed", exc)
    if value is not None:
        return value, dict(heads)
    return {"v": VERSION, "ok": False, "why": "error" if failed else "warming"}, {}


def _rebuild(host, epoch, gen, now):
    """裏の 1 本: 材料を集めてまとめを作り、拒否の数を state.json へ足す。持ち物を付け替えた後・失効の後の結果は捨てる。"""
    value, heads = None, {}
    try:
        materials = collect(host, now)
        value = build_brief(materials, now)
        heads = finished_index(materials)
    except Exception as exc:              # 材料の形が壊れていても daemon を落とさない（理由コードだけ）
        _log("brief-error", exc)
    try:
        _flush_denied(host)
    except Exception as exc:
        _log("state-error", exc)
    with _LOCK:
        if _STATE["epoch"] != epoch:
            return
        _STATE["running"] = False
        if _STATE["gen"] != gen:
            return
        if value is not None:
            _STATE["brief"], _STATE["fin"], _STATE["failed"] = value, heads, False
        else:
            _STATE["failed"] = True


def collect(host, now):
    """まとめの材料を持ち物から集める。どれかが読めなくても残りで作る（読めない所は None）。名簿の行は持ち物の側で
    本文・パス・問いの文を落としてある（office は数えるのに要る鍵だけ）。"""
    got = {"config": _safe("config-unreadable", host["config"]),
           "lang": _safe("lang-unreadable", host["lang"]),
           "office": _safe("office-unreadable", host["office"])}
    if not isinstance(got["office"], dict):
        got["office"] = None
    employees = [row for row in _list((got["office"] or {}).get("employees")) if isinstance(row, dict)]
    got["finished"] = _safe("finished-unreadable", host["finished"], now, employees)
    got["gauge"] = _safe("gauge-unreadable", host["codex_gauge"], now)
    got["state"] = _state(host)          # R143-S1a-3: 朝の時刻の材料（日ごとの最初の発話）・前回の報告の時刻（読むだけ）
    return got


def _safe(code, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:              # 1 つの材料の失敗で全体を止めない（理由コードだけ）
        _log(code, exc)
        return None


def build_brief(materials, now):
    """材料（collect の形）から常時のまとめを組む（純関数・本文なし・8KB 以下）。形の正本= docs/boss.md。"""
    lang = materials.get("lang") if materials.get("lang") in LANGS else "ja"
    office = materials.get("office") if isinstance(materials.get("office"), dict) else None
    state = materials.get("state") if isinstance(materials.get("state"), dict) else {}
    rows = _rows(office)
    fin_block, fin_counts = _finished_block(materials.get("finished"))
    counts = {"waiting": None, "stopped": None, "working": None, **fin_counts,
              "newFinished": _new_finished(materials.get("finished"), state) if fin_block["ok"] else None}
    waiting, stopped, by_kind, longest = [], [], {}, 0
    if rows is not None:
        turn = sorted((row for row in rows if needs_attention(row)), key=_queue_key)
        halted = sorted((row for row in rows if not needs_attention(row) and err_of(row)),
                        key=lambda row: (_err_ago(row), _display(row), _text(row.get("session"))))
        counts["waiting"] = len(turn)
        counts["stopped"] = len(halted)
        counts["working"] = sum(1 for row in rows if not needs_attention(row) and row.get("state") == "working")
        waiting = [_waiting_item(row) for row in turn[:LIST_MAX]]
        stopped = [_stopped_item(row) for row in halted[:LIST_MAX]]
        for row in halted:
            kind = err_of(row)
            by_kind[kind] = by_kind.get(kind, 0) + 1
        longest = max((wait_seconds(row) for row in turn), default=0)
    quota = _quota(office, materials.get("gauge"), now)
    out = {"v": VERSION, "ok": True, "at": int(now), "lang": lang, "counts": counts,
           "waiting": waiting, "stopped": stopped, "finished": fin_block, "quota": quota,
           "schedule": morning_schedule(materials.get("config"), state, lang), "ai": _ai_view(materials.get("config"))}
    claude = quota["claude"]["pct"] if quota["claude"] else None
    out["prose"] = prose(lang, counts, fin_block, by_kind, longest, claude)
    return out


def _list(value):
    return value if isinstance(value, list) else []


def _rows(office):
    """名簿の行（画面と同じ: roster があれば roster・無ければ employees）。読めなければ None。"""
    if office is None:
        return None
    roster = [row for row in _list(office.get("roster")) if isinstance(row, dict)]
    return roster or [row for row in _list(office.get("employees")) if isinstance(row, dict)]


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _num(value):
    return float(value) if _is_num(value) else 0.0


def _text(value):
    return value if isinstance(value, str) else ""


def needs_attention(row):
    """あなたの番か（world.js の needsAttention と同じ: attention が真偽ならそれ・無ければ許可待ちの分か問いの有無）。"""
    attn = row.get("attention")
    if isinstance(attn, bool):
        return attn
    return _num(row.get("approvalMin")) > 0 or bool(row.get("question"))


def attn_kind(row):
    """あなたの番の種類（kind.js の attnKind と同じ順）: plan／perm／question／stuck（番でなければ ""）。"""
    ask = row.get("ask") if isinstance(row.get("ask"), dict) else {}
    if ask.get("tool") == "ExitPlanMode":
        return "plan"
    if ask.get("kind") == "permission":
        return "perm"
    if row.get("question") or ask.get("kind") == "question":
        return "question"
    if _num(row.get("approvalMin")) > 0:
        return "stuck"
    return "stuck" if needs_attention(row) else ""


def err_of(row):
    """止まった理由（kind.js の errOf と同じ: 作業中なら出さない）→ api／limit／ctx（知らない値・無ければ None）。"""
    err = row.get("err")
    if isinstance(err, dict) and err.get("k") in ERR_KINDS and row.get("state") != "working":
        return err["k"]
    return None


def _err_ago(row):
    err = row.get("err") if isinstance(row.get("err"), dict) else {}
    return max(0.0, _num(err.get("ago")))


def wait_seconds(row):
    """待たせている秒（kind.js の waitSeconds と同じ順: 掲示の分 → 許可待ちの分 → 問いなら最後に書いてからの秒 → 止まった経過）。"""
    ask = row.get("ask") if isinstance(row.get("ask"), dict) else None
    if ask is not None and _is_num(ask.get("min")) and ask["min"] >= 0:
        return ask["min"] * 60
    minutes = _num(row.get("approvalMin"))
    if minutes >= 1:
        return minutes * 60
    if row.get("question") or (ask is not None and ask.get("kind") == "question"):
        if _is_num(row.get("age")) and row["age"] >= 0:
            return row["age"]
    return _err_ago(row) if err_of(row) else 0


def wait_word(minutes, lang="ja"):
    """待っている長さの短い語（kind.js の waitWord と同じ刻み）。"""
    m = max(0, int(math.floor(_num(minutes))))
    en = lang == "en"
    if m < 1:
        return "now" if en else "いま"
    if m < 60:
        return f"{m}m" if en else f"{m}分"
    h, r = divmod(m, 60)
    if en:
        return f"{h}h{r}m" if r else f"{h}h"
    return f"{h}時間{r}分" if r else f"{h}時間"


def _display(row):
    """画面の名前と同じ順（title → disp → name → dept）。"""
    for key in ("title", "disp", "name", "dept"):
        if isinstance(row.get(key), str) and row[key]:
            return row[key]
    return ""


def _queue_key(row):
    """あなたの番の並び（listgroups.js の名前の順 → world.js の attentionQueue と同じ: 長く待つ許可待ち → 問い → ほか）。"""
    question = bool(row.get("question"))
    minutes = _num(row.get("approvalMin"))
    rank = 0 if not question and minutes >= STARVE_MIN else (1 if question else 2)
    return (rank, -minutes, _display(row), _text(row.get("session")))


def clean_name(value):
    """表示名: 制御文字・書式文字を落とし、空白を畳み、NAME_MAX 字まで（本文ではなく表示名だけを持つ）。"""
    if not isinstance(value, str):
        return ""
    kept = "".join(ch for ch in unicodedata.normalize("NFC", value) if unicodedata.category(ch)[0] != "C")
    kept = " ".join(kept.split())
    return kept if len(kept) <= NAME_MAX else kept[:NAME_MAX - 1] + "…"


def _sid_head(value):
    return value[:SID_HEAD] if isinstance(value, str) else ""


def _pid(value):
    return value if isinstance(value, str) and _PID.fullmatch(value) else ""


def _waiting_item(row):
    return {"name": clean_name(_display(row)), "kind": attn_kind(row), "waitSec": int(wait_seconds(row)),
            "sidHead": _sid_head(row.get("session")), "projectId": _pid(row.get("projectId"))}


def _stopped_item(row):
    return {"name": clean_name(_display(row)), "k": err_of(row), "agoSec": int(_err_ago(row)),
            "sidHead": _sid_head(row.get("session")), "projectId": _pid(row.get("projectId"))}


def evidence_class(item):
    """証拠の 3 クラス（並びの順）: failed（24 時間の最後の証拠が失敗＝行の札と同じ）→ noProof（最後のターンの中に証拠が
    無い・読めない＝確かめる対象）→ proof（最後のターンの中に証拠がある）。"""
    ev = item.get("evidence")
    if isinstance(ev, dict) and ev.get("kind") == "failed":
        return "failed"
    return "proof" if item.get("evidenceInTurn") is True else "noProof"


def _finished_item(item):
    ev = item.get("evidence")
    evidence = None
    if isinstance(ev, dict) and ev.get("kind") in EVIDENCE_KINDS and _is_num(ev.get("ago")):
        evidence = {"kind": ev["kind"], "ago": int(ev["ago"])}
    in_turn = item.get("evidenceInTurn")
    return {"name": clean_name(item.get("name")), "sidHead": _sid_head(item.get("sid")),
            "projectId": _pid(item.get("projectId")),
            "finishedAt": int(item["finishedAt"]) if _is_num(item.get("finishedAt")) else None,
            "inRoster": item.get("inRoster") is True, "listening": item.get("listening") is True,
            "evidence": evidence, "evidenceInTurn": in_turn if isinstance(in_turn, bool) else None}


def _finished_block(fin):
    """finished_json の結果 → (まとめの finished の欄, 数)。読めないときは空と区別する（ok=false・数は None）。"""
    empty = {k: [] for k in EVIDENCE_CLASSES}
    if not isinstance(fin, dict) or fin.get("ok") is not True:
        why = fin.get("why") if isinstance(fin, dict) and fin.get("why") in FIN_WHY else "error"
        return ({"ok": False, "why": why, **empty, "more": 0},
                {"finished": None, "failed": None, "noProof": None, "noProofEarlier": None, "proof": None})
    lists, earlier = {k: [] for k in EVIDENCE_CLASSES}, 0
    for item in _list(fin.get("items")):
        if not isinstance(item, dict):
            continue
        cls = evidence_class(item)
        lists[cls].append(item)
        if cls == "noProof" and isinstance(item.get("evidence"), dict):
            earlier += 1                  # 24 時間以内の前のターンには証拠がある
    block = {"ok": True, "why": "capped" if fin.get("why") == "capped" else ""}
    block.update({k: [_finished_item(item) for item in v[:LIST_MAX]] for k, v in lists.items()})
    block["more"] = sum(max(0, len(v) - LIST_MAX) for v in lists.values())
    counts = {"finished": sum(len(v) for v in lists.values()), "failed": len(lists["failed"]),
              "noProof": len(lists["noProof"]), "noProofEarlier": earlier, "proof": len(lists["proof"])}
    return block, counts


def _new_finished(fin, state):
    """前回の報告（朝の通知の回＝state.json の lastReportAt）のあとに終わった数。まだ報告が無ければ None（文に出さない）。"""
    last = state.get("lastReportAt")
    if not _is_num(last) or not isinstance(fin, dict):
        return None
    return sum(1 for item in _list(fin.get("items"))
               if isinstance(item, dict) and _is_num(item.get("finishedAt")) and item["finishedAt"] > last)


def _display_pct(used):
    """表示の % （usageRows と同じ: 四捨五入・境目〔80・100〕を丸めで越えない）。"""
    used = max(0.0, min(100.0, float(used)))
    pct = int(math.floor(used + 0.5))
    if pct in (QUOTA_NOTE_PCT, FULL_PCT) and used < pct:
        pct -= 1
    return pct


def _quota(office, gauge, now):
    """枠（Claude の週は名簿の JSON の res から・Codex の週は rollout の値から）。読めない方は None。"""
    res = office.get("res") if office is not None and isinstance(office.get("res"), dict) else {}
    claude = None
    if _is_num(res.get("sevenDay")):
        stale = not _is_num(res.get("staleSec")) or res["staleSec"] >= USAGE_STALE_SEC
        claude = {"pct": _display_pct(res["sevenDay"]), "resetsAt": None, "stale": stale}
    week = codex_week(gauge, now)
    codex = None if week is None else {"pct": week["pct"], "resetsAt": week["resetsAt"], "stale": week["stale"]}
    return {"claude": claude, "codex": codex}


def _ai_view(raw):
    """AI の欄（この段に AI は無い＝いつも enabled:false。同意の仕組みは後の段）。reason は固定の語。"""
    raw = raw if isinstance(raw, dict) else {}
    if not ai_env_allowed():
        reason = "env-off"
    elif raw.get("ai") is True:
        reason = "no-consent"
    else:
        reason = "off"
    return {"enabled": False, "available": False, "reason": reason, "running": False, "last": None}


# ── 文（画面・朝の通知・日報が同じ文を使う）───────────────────────────────────────

_FIN_WHY_TEXT = {
    "ja": {"no-hook": "hook が未配線", "timeline-off": "タイムラインが OFF", "db-busy": "記録が使用中",
           "error": "読み取りの失敗"},
    "en": {"no-hook": "hooks are not wired", "timeline-off": "the timeline is off", "db-busy": "the log is busy",
           "error": "a read error"},
}
_ERR_TEXT = {"ja": {"limit": "利用上限", "api": "API エラー", "ctx": "会話の長さ"},
             "en": {"limit": "usage limit", "api": "API error", "ctx": "context length"}}


def prose(lang, counts, fin, stopped_by_kind, longest_sec, claude_pct):
    """3 文まで（純関数・数と固定の語だけ＝名前も本文も入れない）。①終わった（証拠の 3 クラス）②止まった（0 なら無し）
    ③あなたの番（＋Claude の週が 80% 以上なら 1 文）。"""
    ja = lang != "en"
    out = []
    if not fin.get("ok"):
        why = _FIN_WHY_TEXT["ja" if ja else "en"].get(fin.get("why"), _FIN_WHY_TEXT["ja" if ja else "en"]["error"])
        out.append(f"終わった人は読めませんでした（{why}）。" if ja else f"Couldn't read who finished ({why}).")
    elif not counts.get("finished"):
        out.append("返事を待っている人（終わった）はいません。" if ja else "Nobody has finished and is waiting for your reply.")
    else:
        earlier = counts.get("noProofEarlier") or 0
        if ja:
            none = f"{counts['noProof']}" + (f"〔うち前のターンにあり {earlier}〕" if earlier else "")
            line = (f"返事を待っている人（終わった）は {counts['finished']} 本（このターンの証拠あり {counts['proof']}・"
                    f"なし {none}・失敗 {counts['failed']}）。")
        else:
            none = f"{counts['noProof']}" + (f" [{earlier} had proof in an earlier turn]" if earlier else "")
            line = (f"{counts['finished']} finished and waiting for your reply (proof this turn {counts['proof']} · "
                    f"none {none} · failed {counts['failed']}).")
        if counts.get("newFinished") is not None:
            line += (f"うち {counts['newFinished']} 本は前回の報告のあとに終わりました。" if ja
                     else f" {counts['newFinished']} of them finished since the last report.")
        if fin.get("why") == "capped":
            line += "新しい分だけを数えました。" if ja else " Only the newest were counted."
        out.append(line)
    if counts.get("stopped"):
        table = _ERR_TEXT["ja" if ja else "en"]
        parts = [f"{table[k]} {stopped_by_kind[k]}" for k in ERR_KINDS if stopped_by_kind.get(k)]
        joined = "・".join(parts) if ja else " · ".join(parts)
        out.append(f"止まった人は {counts['stopped']} 本（{joined}）。" if ja else f"{counts['stopped']} stopped ({joined}).")
    line = ""
    if counts.get("waiting") is not None:
        n = counts["waiting"]
        if n == 0:
            line = "あなたの番はありません。" if ja else "Nothing is waiting for you."
        elif longest_sec >= 60:
            word = wait_word(longest_sec / 60, "ja" if ja else "en")
            line = (f"あなたの番は {n} 件で、いちばん長い待ちは {word}です。" if ja
                    else f"{n} waiting for you; the longest has waited {word}.")
        else:
            line = f"あなたの番は {n} 件です。" if ja else f"{n} waiting for you."
    if _is_num(claude_pct) and claude_pct >= QUOTA_NOTE_PCT:
        note = (f"Claude の週の枠が {int(claude_pct)}% です。重い作業は戻ってから、または Codex へ。" if ja
                else f"Claude's weekly quota is at {int(claude_pct)}%. Heavy work can wait for the reset or go to Codex.")
        line = (line + note) if ja else (f"{line} {note}" if line else note)
    if line:
        out.append(line)
    return out


# ── 朝夕の時刻・朝の通知の文（R143-S1a-3・純関数）─────────────────────────────────────

def _hhmm_min(value):
    """"HH:MM" → その日の 0 時からの分。"""
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _min_hhmm(value):
    value = int(value) % (24 * 60)
    return f"{value // 60:02d}:{value % 60:02d}"


def _speech_days(state):
    """state.json の firstSpeech.days（日ごとの最初の人の発話の分）のうち形の正しい物だけ。"""
    block = state.get("firstSpeech") if isinstance(state, dict) and isinstance(state.get("firstSpeech"), dict) else {}
    days = block.get("days") if isinstance(block.get("days"), dict) else {}
    return {day: minute for day, minute in days.items()
            if isinstance(day, str) and _DAY.fullmatch(day) and type(minute) is int and 0 <= minute < 24 * 60}


def morning_schedule(config, state, lang="ja"):
    """朝夕の時刻（brief の schedule・tick の窓）。朝＝設定の HH:MM か auto（直近 14 日の最初の人の発話の中央値の 25 分前・5 分刻みに
    切り下げ・04:30〜09:30・5 日に満たなければ 07:00）・夕＝設定（既定 19:30）。理由は 1 行（amWhy）・amFrom＝auto／default／setting。"""
    view = config_view(config)["schedule"]
    ja = lang != "en"
    days = _speech_days(state)
    out = {"am": None, "amFrom": "", "amWhy": "", "days": len(days), "median": None, "pm": view["pm"]}
    if view["am"] != "auto":
        out.update(am=view["am"], amFrom="setting", amWhy="設定の時刻" if ja else "Set in settings")
        return out
    if len(days) < MORNING_MIN_DAYS:
        start = _min_hhmm(MORNING_DEFAULT)
        out.update(am=start, amFrom="default",
                   amWhy=(f"最初の発話の記録が {len(days)} 日分（5 日に満たない）なので {start}" if ja
                          else f"Only {len(days)} day(s) of first messages (fewer than 5), so {start}"))
        return out
    vals = sorted(days.values())
    half = len(vals) // 2
    median = int(math.floor(vals[half] if len(vals) % 2 else (vals[half - 1] + vals[half]) / 2))
    wanted = (median - MORNING_LEAD) // MORNING_STEP * MORNING_STEP
    am = max(MORNING_EARLIEST, min(MORNING_LATEST, wanted))
    med = _min_hhmm(median)
    if ja:
        why = f"最初の発話の中央値 {med} の {MORNING_LEAD} 分前（{len(vals)} 日）"
        why += "・早すぎるので 04:30" if wanted < am else ("・遅すぎるので 09:30" if wanted > am else "")
    else:
        why = f"{MORNING_LEAD} min before the median first message {med} ({len(vals)} days)"
        why += "; earliest is 04:30" if wanted < am else ("; latest is 09:30" if wanted > am else "")
    out.update(am=_min_hhmm(am), amFrom="auto", amWhy=why, median=med)
    return out


def morning_text(lang, counts):
    """朝の通知 (題, 本文)。件数だけ（名前も本文も入れない・数は build_brief の counts＝prose と同じ関数から）・本文は 90 字以内。"""
    def num(key, unit=""):
        value = counts.get(key)
        return "—" if value is None else (f"{value} {unit}" if unit else str(value))

    proven = counts.get("finished") is not None
    if lang == "en":
        done = num("finished") + (f" ({num('noProof')} unproven)" if proven else "")
        body = (f"Morning — done {done} · stopped {num('stopped')} · your turn {num('waiting')} · "
                + ("open Boss in AI Office" if PANEL_READY else "open AI Office"))
        return "🏢 Good morning", body[:MORNING_TEXT_MAX]
    done = num("finished", "本") + (f"（証拠なし {num('noProof')}）" if proven else "")
    body = (f"おはようございます — 終わった {done}・止まった {num('stopped', '本')}・あなたの番は {num('waiting', '件')}。"
            + ("AI オフィスの『ボス』を開く" if PANEL_READY else "AI オフィスを開く"))
    return "🏢 おはようございます", body[:MORNING_TEXT_MAX]


def morning_report(materials, now):
    """朝の通知 (題, 本文) か None（何も無ければ鳴らさない＝沈黙の決まり: 終わった・止まった・あなたの番がどれも 0 か読めない）。
    消音の Bot（名簿の写しの quiet）の相談は数えない（鳴らす根拠にも本文の数にもしない・R128 #4）。"""
    office = materials.get("office") if isinstance(materials.get("office"), dict) else None
    if office is not None:
        office = dict(office, **{key: [row for row in _list(office.get(key))
                                       if not (isinstance(row, dict) and row.get("quiet") is True)]
                                 for key in ("roster", "employees")})
    brief = build_brief(dict(materials, office=office), now)
    counts = brief["counts"]
    if not any(counts.get(key) for key in ("finished", "stopped", "waiting")):
        return None
    return morning_text(brief["lang"], counts)


# ── 返事の提案の回収（R143-S2a・計画 §3.3(a2)・AI なし・正規表現だけ）──────────────────────────────────────────
# 材料は持ち物 reply_tail（最後の text ブロック全体）。拾うのは末尾 1,500 字の中で始まる行だけ（コードの囲みの内外は全体で決める）。
# 拾った行だけを返し、返事の文は持たない（手元の画面に出すだけ・書かない）。太字は対になった物だけを外す（識別子・コードは触らない）。
#   ① 見出し: 行頭（空白・引用・# ・箇条書きの記号・番号・太字・括弧を除いて）が見出しの語（提案・次の一手・おすすめ・推し・
#      Recommended と英語の同じ意味の語）で始まり、語（と番号「提案 1」・括弧の注「（推し順）」＝80 字まで・中に「：」「＝」が
#      入ってよい・つなぎ＋見出しの語「提案と次の一手」・見出しの名詞「提案一覧」「おすすめの進め方」）だけの行か、その後にコロンが
#      続く行。ほかの字が残る行は短くても見出しにしない（「提案どおり進めました」「提案の件」「提案 3 件を反映」）。
#      語の直後が助詞（は・が・を）の行（「提案は 3 つです。」）は、次の空でない行が箇条書きのときだけ見出し（コロンの後の文は無い）。
#      「提案した」「提案する」のように語の直後が助詞でない文の行は見出しにしない。見出しの語で始まらなくても、飾りを除いて
#      PROPOSAL_HEAD 字以内で文の終わりで閉じず、推しの語が括弧の注の中にだけある行（「次の提案（推しが先頭）」）は、次の空でない
#      行が箇条書きのときだけ見出し（この行は推しの行として足さない）。コロンの後の文と、直後の箇条書き（字下げの深い入れ子と
#      続きの行は数えない・見出しが箇条書きの 1 行なら、その子だけ）を提案に。ただしコロンの後の文の最初の文（「。」まで・無ければ
#      行の終わりまで）が「ました」「でした」で終わるとき（済んだことの報告「提案 2（…）: …に足しました。」）は、その文を提案に
#      しない（切る前の文で見る・文の終わりの括弧の注は見ない）。その行の箇条書きの子も同じ判定で済んだ報告なら拾わない。見出しだけの行とふつうの箇条書きの
#      提案の行には、この判定を掛けない。見出しが幾つかあれば、返事の末尾に近い方から 3 本。コードの囲み（```）の中は読まない。
#   ② 推し: 行頭 PROPOSAL_HEAD 字に推しの語（推し・おすすめ・推奨・Recommended）がある行（機械が付ける印）。①の行なら印を付け
#      （箇条書きの行にもともと推しの語があるときだけ）、①の外の行は空きがあれば足す（見出しだけの行・注の中だけの推しの見出し・
#      拾わなかった済んだ報告は足さない・助詞の見出し「推しは…。」は行の文を足す）。
#   ③ どれにも当たらない返事は何も出さない（末尾を代わりに見せない）。各行は 40 字で切る・最大 3 行。

def _unbold(part):
    part = _BOLD_STAR.sub(r"\1", part)
    # __…__ は中身が識別子の形なら残す（__init__）。ただし中身が見出しの語そのもの（__Suggestions__）なら ** と同じに外す
    return _BOLD_UNDER.sub(lambda m: m.group(0) if _IDENT.fullmatch(m.group(1)) and not _HEAD_WORD.fullmatch(m.group(1))
                           else m.group(1), part)


def _unemphasize(text):
    """対になった Markdown の太字（**…**・__…__）だけを外す。バッククォートの中は触らない・「__init__.py」のような識別子は残す。"""
    out, last = [], 0
    for span in _CODE_SPAN.finditer(text):
        out += [_unbold(text[last:span.start()]), span.group(0)]
        last = span.end()
    out.append(_unbold(text[last:]))
    return "".join(out)


def _plain(text):
    """表示の文: 対になった太字の印を外し、制御文字・書式文字を落とし、空白を畳む。"""
    kept = "".join(ch for ch in unicodedata.normalize("NFC", _unemphasize(text))
                   if unicodedata.category(ch)[0] != "C")
    return " ".join(kept.split())


def _clip(text):
    """表示の 1 行: 空白だけを両端から外して 40 字で切る（本文の頭の「-」「・」「:」は意味のある字＝--dry-run・負の数を残す。
    飾りは見出し・箇条書きの記号として認めた位置〔_lead・_COLON〕でだけ外す）。"""
    text = _plain(text).strip()
    return text if len(text) <= PROPOSAL_CHARS else text[:PROPOSAL_CHARS - 1] + "…"


def _lead(line):
    """行頭の飾りを外す → (残り, 箇条書きの行か)。箇条書きの記号は最初の 1 つだけ数える。"""
    rest, bullet = line, False
    for _ in range(12):
        m = None if bullet else _BULLET.match(rest)
        if m and m.end():
            rest, bullet = rest[m.end():], True
            continue
        m = _DECOR.match(rest)
        if m and m.end():
            rest = rest[m.end():]
            continue
        break
    return rest, bullet


def _rec_only_in_note(title):
    """推しの語が括弧の注の中にだけある（「次の提案（推しが先頭）」「次に効きそうなこと（推しを先頭に）」）。"""
    notes = _NOTES.findall(title)
    return any(_REC_WORD.search(note) for note in notes) and not _REC_WORD.search(_NOTES.sub("", title))


def _done(text):
    """済んだことの報告か: 最初の文（「。」まで・無ければ行の終わりまで）が「ました」「でした」で終わる（切る前の文で見る・
    文の終わりの括弧の注は見ない）。"""
    first = _plain(text).split("。", 1)[0].rstrip()
    return _TAIL_NOTES.sub("", first).rstrip().endswith(_DONE_ENDS)


def _head_rest(after):
    """見出しの語の後ろから、付いてよい物（番号・括弧の注・閉じる飾り・つなぎ＋見出しの語・見出しの名詞）を読み飛ばした残り。"""
    for _ in range(8):
        for part in (_HEAD_CLOSE, _HEAD_INDEX, _HEAD_CLOSE, _HEAD_NOTE, _HEAD_CLOSE):   # 語の後の番号・括弧の注・閉じる飾り
            got = part.match(after)
            after = after[got.end():] if got else after
        word = _HEAD_WORD.match(after, _HEAD_JOIN.match(after).end())
        noun = _HEAD_NOUN.match(after)
        if word:
            after = after[word.end():]
        elif noun:
            after = after[noun.end():]
        else:
            break
    return after


def _parse_line(line):
    """1 行 → {indent, bullet, head, lead, noted, strict, inline, text, done, rec, draft}。head＝見出しの行・lead＝見出しかは次の行で
    決まる行（語の直後が助詞・注の中だけの推し＝_reply_rows）・noted＝注の中だけの推しの見出し（推しの行として足さない）・
    strict＝コロンの後に文のある見出し（子にも済んだ報告の判定を掛ける）・inline＝見出しのコロンの後の文（済んだ報告なら空）・
    text＝行の文・done＝行の文が済んだことの報告か・draft＝推しの行の下書きの印（_draft_mark・推しでない行は None）。"""
    indent = len(line) - len(line.lstrip(" \t　"))
    rest, bullet = _lead(_unemphasize(line))
    head, lead, noted, strict, inline = False, False, False, False, ""
    m = _HEAD_WORD.match(rest)
    if m:
        after = rest[m.end():]
        close = _HEAD_CLOSE.match(after)
        if (after[close.end():] if close else after)[:1] in _PARTICLES:   # 「提案は…。」「**提案**が…」
            lead = True
        else:
            after = _head_rest(after)
            colon = _COLON.match(after)
            if colon:
                said = after[colon.end():]
                head, strict = True, bool(_plain(said))
                inline = "" if _done(said) else _clip(said)   # 済んだことの報告（「…に足しました。」）は提案にしない
            elif _plain(after):                # 付いてよい物の後に字が残る行（「提案どおり進めました」「提案の件」）は短くても見出しにしない
                head = False
            else:                              # 語（と番号・注・つなぎの語・見出しの名詞）だけの行＝見出し
                head = True
    else:
        title = _plain(rest)
        if len(title) <= PROPOSAL_HEAD and not title.endswith(_SENTENCE_END) and _rec_only_in_note(title):
            lead = noted = True                # 「次の提案（推しが先頭）」＝次の空でない行が箇条書きのときだけ見出し
    rec = bool(_REC_WORD.search(_plain(rest)[:PROPOSAL_HEAD]))
    return {"indent": indent, "bullet": bullet, "head": head, "lead": lead, "noted": noted, "strict": strict,
            "inline": inline, "text": _clip(rest), "done": _done(rest), "rec": rec,
            "draft": _draft_mark(line, rest) if rec else None}


def _quote_split(line):
    """行頭の引用の印（>）を外す → (引用の深さ, 残り)。印の後の空白 1 つも外す。"""
    depth, rest = 0, line
    for _ in range(len(line)):
        m = _QUOTE.match(rest)
        if not m:
            break
        depth += 1
        rest = rest[m.end():]
        rest = rest[1:] if rest[:1] == " " else rest
    return depth, rest


def _reply_rows(lines, first=0):
    """行の並び → _parse_line の結果の並び（空の行と first より前の行は None・コードの囲みの中と囲みの行は文の無い行＝見出しにも
    推しにもしない）。囲みの内外は返事の全体で決める（first より前の行も数える）: 引用の印（>）を外してから見る・開く行＝` か ~ が
    3 つ以上（` の囲みは後ろの文に ` を含まない）・閉じる行＝開いた字と同じ字で同じ数以上（後ろは空白だけ）か、囲みを開いた引用が
    終わった行（引用が浅くなった）。語の直後が助詞の行（lead）は、次の空でない行が箇条書きのときだけ見出しにする。"""
    rows, fence = [], None                     # fence＝(字, 数, 開いた引用の深さ)
    for i, line in enumerate(lines):
        depth, body = _quote_split(line)
        if fence is not None and depth < fence[2]:
            fence = None                       # 引用が終わった＝その中の囲みも終わる
        m = _FENCE.match(body)
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence = None
            rows.append(_CODE_ROW)
        elif m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = (m.group(1)[0], len(m.group(1)), depth)
            rows.append(_CODE_ROW)
        elif i < first or not line.strip():
            rows.append(None)
        else:
            rows.append(_parse_line(line))
    following = None
    for row in reversed(rows):
        if row is None:
            continue
        if row["lead"]:
            row["head"] = following is not None and following["bullet"]
        following = row
    return rows


def _block(rows, at):
    """rows[at] の見出しに続く提案の行 → ([(行の番号, 文)], 走査した行の番号)。文のある行は最大 PROPOSAL_MAX・文が "" の行＝
    コロンの後に文のある見出しの子で、済んだことの報告（拾わない・推しでも足さない）。走査した行＝このまとまりの中と数えた行の
    全部（入れ子・続きの行・3 本を超えた兄弟も＝そこから新しいまとまりを作らない）。"""
    head = rows[at]
    out = [(at, head["inline"])] if head["inline"] else []
    kept, base, scanned = len(out), None, set()
    for i in range(at + 1, len(rows)):
        row = rows[i]
        if row is None:                    # 空の行（箇条書きの間の空行も飛ばす）
            continue
        if not row["bullet"]:
            if base is not None and row["indent"] > base:
                scanned.add(i)
                continue                   # 箇条書きの続きの行（字下げ）
            break
        if head["bullet"] and row["indent"] <= head["indent"]:
            break                          # 見出しが箇条書きの 1 行＝兄弟の行は提案の続きでない
        scanned.add(i)
        if base is None:
            base = row["indent"]
        elif row["indent"] > base:
            continue                       # 入れ子の箇条書きは数えない（入れ子の「次の一手:」も新しいまとまりにしない）
        if kept >= PROPOSAL_MAX:
            continue                       # 3 本を超えた兄弟は拾わないが、まとまりの中として数える
        if row["text"] and head["strict"] and row["done"]:
            out.append((i, ""))            # 「提案 2（…）: …」の子の済んだことの報告は拾わない
        elif row["text"]:
            out.append((i, row["text"]))
            kept += 1
    return out, scanned


def proposal_marks(text, pick=None):
    """返事（最後の text ブロック全体）→ {"items": [{"text", "rec"}]（最大 3）, "block": ①の見出しで行を拾えたか, "rec": ②の
    推しの行があるか（見出しだけの行も数える）}。拾うのは末尾 PROPOSAL_SRC_CHARS 字の中で始まる行だけ・コードの囲みの内外は
    返事の全体で決める。純関数（A7 の数え＝tools/boss_stats.py --proposals も同じ関数）。
    R143-S2b: pick にリストを渡すと、下書きにする推しの行の表示の文（_draft_choice＝返事の行の順で決める・表示の順は変えない）か
    None を 1 つ足す（返事の文は渡さない＝表示の 40 字の文だけ）。"""
    if not isinstance(text, str) or not text.strip():
        return {"items": [], "block": False, "rec": False}
    body = _NEWLINE.sub("\n", text)
    lines = body.split("\n")
    first, pos = len(lines), 0
    for i, line in enumerate(lines):           # 拾うのは末尾 PROPOSAL_SRC_CHARS 字の中で始まる行だけ（囲みの内外は全体で決める）
        if pos >= len(body) - PROPOSAL_SRC_CHARS:
            first = i
            break
        pos += len(line) + 1
    rows = _reply_rows(lines, first)
    picked, consumed = [], set()
    for at, row in enumerate(rows):          # 上から: 前の見出しのまとまりの中と数えた行（入れ子の見出しも）は見出しに数えない
        if row is None or not row["head"] or at in consumed:
            continue
        found, scanned = _block(rows, at)
        consumed.update(scanned)
        picked += found
    shown = [(i, t) for i, t in picked if t]
    block = shown[-PROPOSAL_MAX:]             # 返事の末尾に近い方から 3 本（「提案 1:」「提案 2:」の並びもまとめて拾う）
    taken = {i for i, _text in block} | {i for i, t in picked if not t}   # 拾わなかった済んだ報告も推しで足さない
    items = [{"text": t, "rec": rows[i]["rec"]} for i, t in block]
    for i, row in enumerate(rows):
        if len(items) >= PROPOSAL_MAX:
            break
        if row is None or not row["rec"] or row["noted"] or i in taken:
            continue
        t = row["inline"] if row["head"] and not row["lead"] else row["text"]   # 助詞の見出し「推しは…。」は行の文
        if t and all(item["text"] != t for item in items):
            items.append({"text": t, "rec": True})
    if pick is not None:
        pick.append(_draft_choice(rows))
    return {"items": items[:PROPOSAL_MAX], "block": bool(block),
            "rec": any(row is not None and row["rec"] for row in rows)}


def extract_proposals(text):
    """返事（最後の text ブロック全体）→ 提案の行 [{"text", "rec"}]（最大 3・各 40 字・拾えなければ []）。"""
    return proposal_marks(text)["items"]


def finished_index(materials):
    """まとめの「終わった」の会話の id の頭（SID_HEAD 字）→ (会話の id, フォルダの印の組, ターンの印)（メモリだけ・返事の提案を
    引くため）。フォルダの印は finished_json の folderIds（最初と末尾の cwd・名簿で見た cwd の印・読めなければ空）・ターンの印は
    finishedAt（同じ返事に限って提案を使い回す）。頭が重なる会話と、あなたの番の会話（名簿で待っている＝許可・計画の承認・質問）は
    入れない。"""
    fin = materials.get("finished") if isinstance(materials, dict) else None
    office = materials.get("office") if isinstance(materials, dict) and isinstance(materials.get("office"), dict) else {}
    turn = {row.get("session") for key in ("roster", "employees") for row in _list(office.get(key))
            if isinstance(row, dict) and needs_attention(row)}
    found = {}
    if isinstance(fin, dict) and fin.get("ok") is True:
        for item in _list(fin.get("items")):
            sid = item.get("sid") if isinstance(item, dict) else None
            if isinstance(sid, str) and sid and sid not in turn:
                folders = tuple(f for f in _list(item.get("folderIds")) if isinstance(f, str) and _PID.fullmatch(f))
                at = int(item["finishedAt"]) if _is_num(item.get("finishedAt")) else None
                found.setdefault(_sid_head(sid), {})[sid] = (folders, at)
    index = {}
    for head, sids in found.items():
        if len(sids) == 1:
            (sid, (folders, at)), = sids.items()
            index[head] = (sid, folders, at)
    return index


def finished_heads(materials):
    """finished_index の会話の id だけ（頭 → 会話の id）。"""
    return {head: entry[0] for head, entry in finished_index(materials).items()}


def _excluded_projects(raw):
    """設定 boss.exclude.projects（「ボスに読ませない」フォルダ・12 桁のフォルダの印＝office_timeline.folder_id）。
    手元の表示でも提案を出さない（一貫のため）。"""
    exclude = raw.get("exclude") if isinstance(raw, dict) and isinstance(raw.get("exclude"), dict) else {}
    return {p for p in _list(exclude.get("projects")) if isinstance(p, str) and _PID.fullmatch(p)}


def _prune_props(now):
    """PROPOSAL_TTL 秒を過ぎた提案の行を、引かれなくてもメモリから消す（report のたびに全体を見る）。"""
    with _LOCK:
        for key in [key for key, (at, _items) in _PROPS.items() if not 0 <= now - at < PROPOSAL_TTL]:
            del _PROPS[key]


def reply_marks(text):
    """返事（最後の text ブロックの全体）→ 返事の印 {"items": 提案の行, "sha": 返事の SHA-1（40 桁）か None, "suspect": 注入の疑い,
    "draft": 下書きにする推しの行の表示の文（40 字）か None（_draft_choice）}（純関数）。返事の文そのものは返さない＝メモリに置くのは
    拾った行（表示の 40 字）と sha と真偽だけ（切る前の行は拾うときに印へ畳む）。"""
    if not isinstance(text, str) or not text.strip():
        return {"items": [], "sha": None, "suspect": False, "draft": None}
    pick = []
    items = proposal_marks(text, pick)["items"]
    return {"items": items,
            "sha": hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest(),
            "suspect": _INJECT.search(unicodedata.normalize("NFKC", text)) is not None,
            "draft": pick[0] if pick else None}


def _reply_marks(host, sid, turn, now):
    """1 人の返事の印（提案の行・下書きの材料）。鍵は (会話の id, ターンの印＝finishedAt)＝同じ返事に限って PROPOSAL_TTL 秒は
    メモリの値（返事を読み直さない）・次のターンが終われば読み直す。"""
    key = (sid, turn)
    with _LOCK:
        hit = _PROPS.get(key)
        if hit is not None and 0 <= now - hit[0] < PROPOSAL_TTL:
            return hit[1]
    marks = reply_marks(_safe("reply-unreadable", host["reply_tail"], sid))
    with _LOCK:
        _PROPS[key] = (now, marks)
        while len(_PROPS) > PROPOSAL_CACHE_MAX:
            _PROPS.pop(next(iter(_PROPS)))
    return marks


def _proposals_for(host, sid, turn, now):
    """1 人の提案の行（返事の印の items）。"""
    return _reply_marks(host, sid, turn, now)["items"]


def with_proposals(brief_value, found):
    """まとめに返事の提案を足した報告（純関数）: found は {会話の id の頭: [提案]}・空の人は載せない。"""
    return dict(brief_value, proposals={head: items for head, items in found.items() if items})


_CONFIG_READ = object()      # report の raw の既定＝ここで設定を読む（drafts は 1 回だけ読んだ写しを渡す）


def report(collect=None, raw=_CONFIG_READ):
    """GET /api/boss/report → まとめ（brief と同じ形）＋ proposals {会話の id の頭: [{text, rec}]}。提案は「終わった」の各行
    （あなたの番でない・ボスに読ませないフォルダでない）の返事の末尾から拾った行だけ。まとめが使えなければ brief と同じ答え。
    設定が読めない回は、除外の有無が分からない＝返事を読まない（提案なしのまとめ・倒す側は読まない側）。除外があるのに
    フォルダの印が分からない会話も読まない・会話のフォルダの印のどれか 1 つでも除外に当たれば読まない。設定 report.proposals が
    偽なら、メモリの値も返事の読み手も見ずに空の proposals（メモリの値は消す）。
    R143-S2b: collect にリストを渡すと、返事を読んだ行 (頭, 会話の id, ターンの印, まとめの行) を足す＝下書き（drafts）が
    提案と同じ門（除外・読めない設定・report.proposals）を通った行だけを使う（門を 2 か所に書かない）。raw は drafts が 1 回だけ
    読んだ設定の写し（report.drafts・report.proposals・除外を同じ値で見る＝途中で設定が替わっても、どちらの設定でも禁じた返事を読まない）。"""
    value, index = _brief_now()
    host = _host()
    if host is not None:
        _prune_props(host["now"]())
    if not isinstance(value, dict) or value.get("ok") is not True or host is None:
        return value
    if raw is _CONFIG_READ:
        raw = _safe("config-unreadable", host["config"])
    if not isinstance(raw, dict):
        return with_proposals(value, {})
    if not config_view(raw)["report"]["proposals"]:
        with _LOCK:
            _PROPS.clear()
        return with_proposals(value, {})
    skip = _excluded_projects(raw)
    now = host["now"]()
    found = {}
    finished = value.get("finished") if isinstance(value.get("finished"), dict) else {}
    for cls in EVIDENCE_CLASSES:
        for item in _list(finished.get(cls)):
            head = item.get("sidHead") if isinstance(item, dict) else None
            if head not in index:
                continue
            sid, folders, turn = index[head]
            if skip and (not folders or any(folder in skip for folder in folders)):
                continue
            found[head] = _proposals_for(host, sid, turn, now)
            if collect is not None:
                collect.append((head, sid, turn, item))
    return with_proposals(value, found)


# ── 下書き（R143-S2b・AI なし・計画 §3.7）──────────────────────────────────────────────
# 返事の末尾に「推し」の行（提案の回収の②＝機械が付ける印）が見つかった人だけ、固定の型で 1 本組む（AI を使わない・ファイルに
# 書かない＝要求のたびに作る）。語の lint に 1 つでも当たる文・注入の疑いのある返事からは作らない。id は d_ ＋
# sha1(会話の id | 返事の sha1 | 型) の先頭 16 桁（同じ返事からは同じ id）。ボスは送らない＝下書きは画面の入力欄に置かれるだけで、
# 送るのは人の送信ボタン（Enter か［↑］）だけ。状態は drafts_state.json に id だけで覚える（文は書かない）。

def draft_lint(text):
    """下書きの語の lint（計画 §3.3(b)）→ 当たった種類の並び（空なら通る）。NFKC に直してから見る・不可視の字は元の文で見る。"""
    if not isinstance(text, str) or not text.strip():
        return ["empty"]
    flat = unicodedata.normalize("NFKC", text)
    hits = [code for code, pattern in _DRAFT_LINT if pattern.search(flat)]
    if _INVISIBLE.search(text):
        hits.append("invisible")
    return hits


def _draft_mark(line, rest):
    """推しの行 → 下書きの印（R143-S2b・行の文は返さない）。line＝元の行（不可視の字はここで見る＝箇条書きの記号の後の制御文字も）・
    rest＝行頭の飾りを外した、表示の 40 字で切る前の全体（否定・形・語の lint はここで見る＝表示で切った後ろの「…公開する」で逃げない）:
    "neg"＝否定の語で始まる（「非推奨:」「おすすめしない案:」「推しはない」「Not recommended:」＝推しの候補から外す）・
    "ok"＝肯定の形（行頭の札か推しの語だけの注＝_REC_LEAD・_REC_NOTE）で、否定の語も不可視の字も無く、全体が語の lint を通る・
    "no"＝それ以外（判別できない・lint に当たる＝その返事からは下書きを作らない）。推した中身の有無は下書きの文で見る（_draft_body）。"""
    if _INVISIBLE.search(line):
        return "no"
    flat = unicodedata.normalize("NFKC", _plain(rest))
    neg = _REC_NEG.search(flat)
    if neg:
        return "neg" if neg.start() == 0 else "no"
    if not (_REC_LEAD.match(flat) or _REC_NOTE.search(flat)) or draft_lint(flat):
        return "no"
    return "ok"


def _draft_choice(rows):
    """下書きにする推しの行の表示の文（40 字）か None（R143-S2b）: 返事の**行の順**に推しの行を見る（提案の表示の順と関係なく）。
    推しの文でない行＝見出しだけの行（コロンの後に文の無い見出し）・注の中だけの推しの見出し（箇条書きでない行＝「次の提案（推しが
    先頭）」・箇条書きの「- 案A（推し）」は推しの行）・済んだことの報告は飛ばす。否定の語で始まる行（"neg"）も飛ばし、残りの最初の
    行が "ok" ならその文・判別できない／lint に当たる行（"no"）が先なら作らない。"""
    for row in rows:
        if row is None or not row["rec"] or (row["noted"] and row["head"] and not row["bullet"]) or row["done"]:
            continue
        said = row["inline"] if row["head"] and not row["lead"] else row["text"]
        if not said or row["draft"] == "neg":
            continue
        return said if row["draft"] == "ok" else None
    return None


def _draft_body(text):
    """下書きの型に入れる推しの中身（R143-S2b）: 表示の文から行頭の札（「推し:」「推しは、」）と推しの語だけの注（「（推し）」）を
    外した残り。中身が無い（推しの語だけ・「なし」の類・次の行を指す札だけ＝「次のとおりです:」）なら ""＝作らない。"""
    if not isinstance(text, str):
        return ""
    label = _REC_LEAD.match(text)
    body = _REC_NOTE.sub("", text[label.end():] if label else text).strip()
    flat = unicodedata.normalize("NFKC", body)
    if not _REC_WORD.sub("", flat).strip(" :、。・-*") or _REC_NONE.fullmatch(flat) or flat.endswith(":"):
        return ""
    return body


def make_draft(sid, marks, lang="ja"):
    """AI なしの下書き（純関数・計画 §3.7）: 返事の印（reply_marks の形）の下書きにする推しの行の文（"draft"＝拾うときに切る前の
    行と返事の行の順で決めた）を固定の型に入れた 1 本 → {"id", "text", "sha", "n"} か None。その行が無い・中身が無い・注入の疑いの
    ある返事・語の lint に当たる文は作らない。行頭の札（「推し:」「推しは、」）と推しの語だけの注（「（推し）」）は型の言葉と
    重なるので外す。sha は会話の id と文の SHA-1 の先頭 16 桁（同じ文を DRAFT_TTL の間は出さない＝drafts_state.json に文の代わりに残す）。"""
    if not isinstance(sid, str) or not sid or not isinstance(marks, dict) or marks.get("suspect") is not False:
        return None
    reply_sha = marks.get("sha")
    if not isinstance(reply_sha, str) or not reply_sha:
        return None
    line = _draft_body(marks.get("draft"))
    if not line:
        return None                                   # 下書きにできる推しの行が無い・中身が無い（「推し: なし」「おすすめ:」）
    kind, form = DRAFT_FORMS.get(lang) or DRAFT_FORMS["ja"]
    text = form.format(line)
    if draft_lint(text):
        return None
    ident = hashlib.sha1(f"{sid}|{reply_sha}|{kind}".encode("utf-8", "surrogatepass")).hexdigest()[:16]
    sha = hashlib.sha1(f"{sid}\n{text}".encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return {"id": "d_" + ident, "text": text, "sha": sha, "n": len(text)}


def draft_rows(rows, marks_of, now, *, lang="ja", book=None, limit=DRAFT_MAX):
    """左の枠の下書きの並び（純関数）→ (出す下書き, 作った下書きの全部)。rows は report が返事を読んだ行 (頭, 会話の id,
    ターンの印, まとめの行)・marks_of(会話の id, ターンの印) は返事の印・book は drafts_state.json の読み（_draft_book_now の形）。
    終わってから DRAFT_TTL を過ぎた返事（expired）・済んだ下書き（送った・見送った）と同じ文は出さない。新しく終わった順に limit 本。
    出す行: {id, session, sidHead, name, text, finishedAt, inRoster, listening, state}（session＝宛先の会話の id の全体＝
    画面の送信ボタンが宛先に使う・ローカルの画面だけ）。"""
    states = (book or {}).get("ids") or {}
    done = (book or {}).get("done") or set()
    shown, made = [], []
    for head, sid, turn, item in rows:
        at = item.get("finishedAt") if isinstance(item, dict) else None
        if not _is_num(at) or not 0 <= now - at < DRAFT_TTL:
            continue
        draft = make_draft(sid, marks_of(sid, turn), lang)
        if draft is None:
            continue
        made.append(draft)
        state = states.get(draft["id"])
        if state in DRAFT_DONE or draft["sha"] in done:
            continue
        shown.append({"id": draft["id"], "session": sid, "sidHead": head, "name": clean_name(item.get("name")),
                      "text": draft["text"], "finishedAt": int(at), "inRoster": item.get("inRoster") is True,
                      "listening": item.get("listening") is True, "state": state if state in DRAFT_STATES else "new"})
    shown.sort(key=lambda d: (-d["finishedAt"], d["name"], d["id"]))
    return shown[:max(0, limit)], made


def drafts():
    """GET /api/boss/drafts → {v, ok, at, on, drafts:[…]}（まとめが使えなければ brief と同じ答え）。下書きは報告（report）が返事を
    読んだ行からだけ作る＝提案と同じ門（除外・読めない設定・report.proposals）。設定 report.drafts が偽・設定が読めないときは
    返事を読まずに空・drafts_state.json が読めないときも空（済んだ下書きを出し直さない側）。on＝設定 report.drafts の今の値
    （config_view＝明るい画面の ⚙「ボスの下書きを出す」が読む・まとめがまだ無い warming や boss.enabled:false の答えにも付ける・
    読めない設定と OFFICE_BOSS=0 のときは on を言わない）。ボスは送らない＝この口は文を返すだけ（宛先の会話の id は全体＝
    画面の送信ボタンが使う・ファイルにも中継にも出さない）。"""
    host = _host()
    raw = _safe("config-unreadable", host["config"]) if host is not None else None
    on = config_view(raw)["report"]["drafts"] if isinstance(raw, dict) and enabled() else None

    def said(value):
        return {**value, "on": on} if on is not None and isinstance(value, dict) else value

    if not on:
        value = brief()
        return said(value if value.get("ok") is not True else {"v": VERSION, "ok": True, "at": value.get("at"), "drafts": []})
    rows = []
    rep = report(rows, raw)                           # 同じ設定の写しで report.proposals・除外も見る（読み直さない）
    if not isinstance(rep, dict) or rep.get("ok") is not True or host is None:
        return said(rep)
    out = {"v": VERSION, "ok": True, "at": rep.get("at"), "on": True, "drafts": []}
    if not rows:
        return out
    now = host["now"]()
    book = _draft_book_now(host, now)
    if book is None:
        return out
    lang = rep.get("lang") if rep.get("lang") in LANGS else "ja"
    shown, made = draft_rows(rows, lambda sid, turn: _reply_marks(host, sid, turn, now), now, lang=lang, book=book)
    with _LOCK:
        for draft in made:
            _DRAFT_SEEN.pop(draft["id"], None)
            _DRAFT_SEEN[draft["id"]] = (draft["sha"], draft["n"])
        while len(_DRAFT_SEEN) > DRAFT_SEEN_MAX:
            _DRAFT_SEEN.pop(next(iter(_DRAFT_SEEN)))
    out["drafts"] = shown
    return out


def _draft_book(text, now):
    """drafts_state.json の中身 → {id: {"state", "at", "n"?, "sha"?}}（形の合う行だけ・DRAFT_TTL より古い行・未来の行と未知の鍵は
    捨てる）。無い（None）は空の台帳。在るのに読めない（JSON が壊れている・空・根や drafts が辞書でない）は ValueError＝「無い」と同じに
    しない（倒す側は出さない側＝済んだ下書きを出し直さない・壊れたファイルを空の台帳で上書きしない）。"""
    if text is None:
        return {}
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise ValueError("drafts state is broken") from exc
    raw = value.get("drafts") if isinstance(value, dict) else None
    if not isinstance(raw, dict):
        raise ValueError("drafts state is broken")
    book = {}
    for ident, rec in raw.items():
        if not _draft_id_ok(ident) or not isinstance(rec, dict):
            continue
        state, at = rec.get("state"), rec.get("at")
        if state not in DRAFT_STATES or not _is_num(at) or not 0 <= now - at < DRAFT_TTL:
            continue
        row = {"state": state, "at": int(at)}
        if type(rec.get("n")) is int and 0 <= rec["n"] <= READ_MAX:
            row["n"] = rec["n"]
        if isinstance(rec.get("sha"), str) and _SHA16.fullmatch(rec["sha"]):
            row["sha"] = rec["sha"]
        book[ident] = row
    return book


def _draft_book_now(host, now):
    """いまの drafts_state.json の読み → {"ids": {id: 状態}, "done": 済んだ文の sha の集合}。読めないときは None（理由コードだけ）。"""
    try:
        book = _draft_book(_read(host, "drafts_state.json"), now)
    except (OSError, ValueError) as exc:
        _log("drafts-unreadable", exc)
        return None
    return {"ids": {ident: rec["state"] for ident, rec in book.items()},
            "done": {rec["sha"] for rec in book.values() if rec["state"] in DRAFT_DONE and "sha" in rec}}


def _record_draft(host, ev, ident):
    """drafts_state.json の 1 行を変える（ロックの中で 読む → 変える → 置き換える・DRAFT_TTL より古い行は捨てる・上限を超えたら
    古い行から捨てる）。送ったは何にも上書きされない・見送ったは送ったでだけ上書きされる。書くのは id・状態・時刻と、字数と
    文の sha だけ（文・宛先は書かない）。字数と sha はメモリ（下書きを出したときの控え）から・メモリに無ければ（常駐を作り直した
    後）ロックの中で読んだ同じ id の行の検めた値を引き継ぐ（送った・見送った文を次のターンで出さない印を消さない）。基準の時刻は
    ロックを取った後に読む（先に取った時刻だと、後から来て先に書いた行を「未来」として捨てる）。壊れたファイルは書き換えない
    （_draft_book の ValueError＝_rmw が書かずに False）。書けたら True。"""
    state = DRAFT_EVENT_STATE[ev]
    with _LOCK:
        seen = _DRAFT_SEEN.get(ident)

    def change(old):
        now = host["now"]()
        book = _draft_book(old, now)
        prev = book.get(ident, {})
        current = prev.get("state")
        if current != "sent" and not (current == "dismissed" and state != "sent"):
            row = {"state": state, "at": int(now)}
            if seen is not None:
                row.update(n=seen[1], sha=seen[0])
            else:
                row.update({key: prev[key] for key in ("n", "sha") if key in prev})
            book[ident] = row
        keep = sorted(book.items(), key=lambda kv: kv[1]["at"])[-DRAFT_STATE_MAX:]
        return json.dumps({"v": VERSION, "drafts": dict(keep)}, ensure_ascii=True, separators=(",", ":"))

    return _rmw(host, "drafts_state.json", change)


def cli_lines(value):
    """officectl.sh boss の 1 画面（文と名前の一覧だけ・返事の本文と提案は出さない）。value は GET /api/boss/brief の答え。"""
    ja = value.get("lang") != "en"
    names = {"ja": {"turn": "あなたの番", "stopped": "止まった", "finished": "終わった", "more": "ほか",
                    "head": "ボスの報告", "classes": ("失敗", "証拠なし", "証拠あり")},
             "en": {"turn": "Your turn", "stopped": "Stopped", "finished": "Finished", "more": "more",
                    "head": "Boss report", "classes": ("failed", "no proof", "proof")}}["ja" if ja else "en"]
    counts = value.get("counts") if isinstance(value.get("counts"), dict) else {}
    at = time.strftime("%H:%M", time.localtime(value["at"])) if _is_num(value.get("at")) else ""
    out = [f"{names['head']}（{at}）" if ja else f"{names['head']} ({at})"]
    out += [line for line in _list(value.get("prose")) if isinstance(line, str)]

    mark = "・" if ja else "- "

    def section(title, n, items, word):
        shown = [item for item in _list(items) if isinstance(item, dict)][:CLI_LIST]
        out.append(f"{title}  {'—' if n is None else n}")
        for item in shown:
            out.append(f"  {mark}{clean_name(item.get('name')) or '—'}{word(item)}")
        if isinstance(n, int) and n > len(shown):
            out.append(f"  {names['more']} {n - len(shown)}")

    def reason(item):
        word = _ERR_TEXT["ja" if ja else "en"].get(item.get("k"), "")
        return "" if not word else (f"（{word}）" if ja else f" ({word})")

    section(names["turn"], counts.get("waiting"), value.get("waiting"), lambda item: "")
    section(names["stopped"], counts.get("stopped"), value.get("stopped"), reason)
    finished = value.get("finished") if isinstance(value.get("finished"), dict) else {}
    rows = [item for cls in EVIDENCE_CLASSES for item in _list(finished.get(cls))]
    section(names["finished"], counts.get("finished"), rows, lambda item: "")
    if finished.get("ok"):
        out.append("  " + " · ".join(f"{label} {counts.get(cls) or 0}"
                                     for label, cls in zip(names["classes"], EVIDENCE_CLASSES)))
    return out


# ── 枠の門（純関数）───────────────────────────────────────────────────────────────

def codex_week(gauge, now):
    """status_board の Codex の行から週の窓（windowMinutes が 10080）を選ぶ。画面の usageRows と同じ選び方: 行そのもの →
    secondary の順に、10080 の窓で usedPercent が有限の物（5 時間の窓が primary の人で 5 時間を週と読まない）。
    戻る時刻を過ぎていれば 0%（窓が戻った）。古い値（status "stale"＝6 時間より前の rollout）はそのまま下限として使う。
    返す: {"used", "pct", "resetsAt", "stale", "old"}・読めなければ None。"""
    if not isinstance(gauge, dict) or gauge.get("status") not in (None, "", "ok", "stale"):
        return None
    for window in (gauge, gauge.get("secondary")):
        if not isinstance(window, dict):
            continue
        minutes = window.get("windowMinutes")
        if isinstance(minutes, bool) or minutes != WEEK_MINUTES or not _is_num(window.get("usedPercent")):
            continue
        used = max(0.0, min(100.0, float(window["usedPercent"])))
        resets = window.get("resetsAt")
        resets = int(resets) if _is_num(resets) and resets > 0 else None
        if resets is not None and resets <= now:
            used, resets = 0.0, None
        old = gauge.get("status") == "stale"
        mtime = gauge.get("sourceMtime")
        stale = old or not _is_num(mtime) or now - mtime >= USAGE_STALE_SEC
        return {"used": used, "pct": _display_pct(used), "resetsAt": resets, "stale": stale, "old": old}
    return None


def gate(trigger, gauge, now, *, skip_pct=SKIP_DEFAULT, allow_credits=False):
    """枠の門（純関数・計画 §3.4 の表）。trigger＝auto（朝夕の自動の回）／press（人が押した回）。見るのは Codex の週だけ。
    返す {"go": run／skip／confirm／refuse, "why": 固定の語, "pct", "resetsAt"}:
      80% 未満（skip_pct 未満）＝自動も押下も走る／skip_pct 以上 95% 未満＝自動は見送り（quota-high）・押下は走る／
      95% 以上 100% 未満＝自動は見送り・押下は確認 1 回／100% 以上＝自動は見送り（quota-full）・押下は断る（allow_credits が
      真なら確認 1 回）／読めない＝自動は見送り（quota-unknown＝失敗側に倒す）・押下は確認 1 回。"""
    if trigger not in TRIGGERS:
        raise ValueError("bad trigger")
    if type(skip_pct) is not int or skip_pct not in SKIP_CHOICES:
        raise ValueError("bad skip_pct")
    week = codex_week(gauge, now)
    if week is None:
        return {"go": "skip" if trigger == "auto" else "confirm", "why": "quota-unknown", "pct": None, "resetsAt": None}
    used = week["used"]
    if used >= FULL_PCT:
        go = "skip" if trigger == "auto" else ("confirm" if allow_credits is True else "refuse")
        why = "quota-full"
    elif trigger == "auto":
        go, why = ("skip", "quota-high") if used >= skip_pct else ("run", "")
    else:
        go, why = ("confirm", "quota-high") if used >= CONFIRM_PCT else ("run", "")
    return {"go": go, "why": why, "pct": week["pct"], "resetsAt": week["resetsAt"]}


# ── 設定（POST の口）───────────────────────────────────────────────────────────────

def _hhmm(value):
    return isinstance(value, str) and _HHMM.fullmatch(value) is not None


def config_view(raw):
    """設定の実際に効く形（既定を埋める・知らない値は既定へ）。ai・allowCredits は同意の仕組みが入るまでいつも偽。"""
    raw = raw if isinstance(raw, dict) else {}
    sched = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else {}
    report = raw.get("report") if isinstance(raw.get("report"), dict) else {}
    skip = raw.get("skipAbovePct")
    am, pm = sched.get("am"), sched.get("pm")
    return {"enabled": raw.get("enabled") is not False, "ai": False, "allowCredits": False,
            "skipAbovePct": skip if type(skip) is int and skip in SKIP_CHOICES else SKIP_DEFAULT,
            "schedule": {"am": am if am == "auto" or _hhmm(am) else SCHEDULE_DEFAULT["am"],
                         "pm": pm if _hhmm(pm) else SCHEDULE_DEFAULT["pm"]},
            "report": {k: report.get(k) is not False for k in REPORT_KEYS},
            "bossVersionStrict": raw.get("bossVersionStrict") is True}


def parse_config(data):
    """POST /api/boss/config の本文を検める → (変える分, None) か (None, 断りの理由)。受けるのは閉じた表の値だけ
    （真偽・選択肢の数・"auto"・時刻 HH:MM＝自由文を受けない）。ai・allowCredits を真にするのは断る（同意の仕組みは後の段）。"""
    if not isinstance(data, dict) or not data:
        return None, "bad body"
    if set(data) - CONFIG_KEYS:
        return None, "unknown keys"
    patch = {}
    for key, value in data.items():
        if key in _CONFIG_BOOL:
            if not isinstance(value, bool):
                return None, "bad value"
            if value and key in _CONSENT:
                return None, "consent-required"
            patch[key] = value
        elif key == "skipAbovePct":
            if type(value) is not int or value not in SKIP_CHOICES:
                return None, "bad value"
            patch[key] = value
        elif key == "schedule":
            if not isinstance(value, dict) or not value or set(value) - {"am", "pm"}:
                return None, "bad value"
            if not all(_hhmm(v) or (part == "am" and v == "auto") for part, v in value.items()):
                return None, "bad value"
            patch[key] = dict(value)
        else:                             # report
            if not isinstance(value, dict) or not value or set(value) - set(REPORT_KEYS):
                return None, "bad value"
            if not all(isinstance(v, bool) for v in value.values()):
                return None, "bad value"
            patch[key] = dict(value)
    return patch, None


def apply_config(old, patch):
    """今の boss の鍵に変える分を重ねる（入れ子は 1 段だけ重ねる・知らない鍵は残す）。"""
    new = dict(old) if isinstance(old, dict) else {}
    for key, value in patch.items():
        if isinstance(value, dict):
            base = new.get(key) if isinstance(new.get(key), dict) else {}
            new[key] = {**base, **value}
        else:
            new[key] = value
    return new


def _config_on(host):
    """設定の止め方（boss.enabled:false）。読めないときは止めない（環境の止め方は別にある）。"""
    raw = _safe("config-unreadable", host["config"])
    return config_view(raw)["enabled"]


def post_config(data):
    """POST /api/boss/config → (HTTP の番号, 本文)。書くのは office_config.json の boss の鍵だけ（持ち物の側で）。"""
    if not enabled():
        return 200, _disabled("env-off")
    host = _host()
    if host is None:
        return 503, {"ok": False, "error": "detached"}
    patch, why = parse_config(data)
    if patch is None:
        return 400, {"ok": False, "error": why}
    try:
        new = host["write_boss_config"](lambda old: apply_config(old, patch))
    except (OSError, ValueError) as exc:
        _log("config-write-failed", exc)
        return 400, {"ok": False, "error": "could not save"}
    invalidate()
    return 200, {"ok": True, "boss": config_view(new)}


# ── 数える口（POST の口）・拒否の数 ─────────────────────────────────────────────────

def parse_event(data):
    """POST /api/boss/event の本文を検める → (書く行, None) か (None, 断りの理由)。事象も欄も値も表の物だけ（自由文を受けない）。
    値は表の並びの物か、表の関数が形を認めた物（下書きの id・範囲の中の数）だけ。欄は全部要る（足りない・余計な欄は断る）。"""
    if not isinstance(data, dict):
        return None, "bad body"
    ev = data.get("ev")
    if not isinstance(ev, str) or ev not in EVENTS:
        return None, "unknown event"
    fields = EVENTS[ev]
    if set(data) - {"ev"} - set(fields):
        return None, "unknown keys"
    rec = {"ev": ev}
    for key, allowed in fields.items():
        value = data.get(key)
        ok = allowed(value) if callable(allowed) else any(type(value) is type(a) and value == a for a in allowed)
        if not ok:
            return None, "bad value"
        rec[key] = value
    return rec, None


def _rate_ok(now=None):
    """画面の事象の流量の上限（この daemon の中だけ・メモリ）。上限の中なら数えて True。"""
    now = time.monotonic() if now is None else now
    limit, window = EVENT_RATE
    with _LOCK:
        while _RATE and now - _RATE[0] >= window:
            _RATE.pop(0)
        if len(_RATE) >= limit:
            return False
        _RATE.append(now)
        return True


def post_event(data):
    """POST /api/boss/event → (HTTP の番号, 本文)。数だけを stats.jsonl へ（本文・会話の id は書かない）。
    R143-S2b: 下書きの事象は drafts_state.json に id の状態を覚え（_record_draft）、stats.jsonl には id を除いた数だけを書く。
    状態を覚えられなければ 400・状態は覚えたが数の記録だけ書けなければ 200 の {"ok": true, "stats": false}（見送りは取り消さない）。"""
    if not enabled():
        return 200, _disabled("env-off")
    host = _host()
    if host is None:
        return 503, {"ok": False, "error": "detached"}
    if not _config_on(host):
        return 200, _disabled("off")
    rec, why = parse_event(data)
    if rec is None:
        return 400, {"ok": False, "error": why}
    if not _rate_ok():
        return 429, {"ok": False, "error": "too many events"}
    saved = rec["ev"] in DRAFT_EVENT_STATE
    if saved and not _record_draft(host, rec["ev"], rec["id"]):
        return 400, {"ok": False, "error": "could not record"}
    if not _append_stat(host, {k: v for k, v in rec.items() if k != "id"}):
        # 下書きの状態は覚えた（見送った・送ったは取り消さない）＝数の記録だけ書けなかったことを分けて返す
        return (200, {"ok": True, "stats": False}) if saved else (400, {"ok": False, "error": "could not record"})
    return 200, {"ok": True}


def claim_notice(data):
    """POST /api/boss/notice（本文＝{id} だけ）→ (HTTP の番号, 本文)。頁が知らせを出す前に引き取る: 待っている知らせと id が合い、
    待つ時間の内なら引き取って `{ok:true, show:true}`（数の記録 `{ev:"notice", res:"page"}`）・ほかは `show:false`（出さない）。
    引き取りと Mac の通知へ戻すのは同じロックの中で決める＝同じ知らせを両方で出さない。"""
    if not enabled():
        return 200, _disabled("env-off")
    host = _host()
    if host is None:
        return 503, {"ok": False, "error": "detached"}
    if not _config_on(host):
        return 200, _disabled("off")
    if not isinstance(data, dict) or set(data) != {"id"} or not isinstance(data["id"], str) or not NOTICE_ID.match(data["id"]):
        return 400, {"ok": False, "error": "bad value"}
    if not _rate_ok():
        return 429, {"ok": False, "error": "too many events"}
    now = host["now"]()
    with _LOCK:
        note = _STATE["notice"]
        show = _STATE["host"] is host and note is not None and note["id"] == data["id"] and now < note["until"]
        if show:
            _STATE["notice"] = None
    if show and _opened_since(host, note["since"]) is True:   # 渡した後に報告を開いた＝もう知らせない（見直し 1 回目）
        _append_stat(host, {"ev": "notice", "res": "opened"})
        return 200, {"ok": True, "show": False}
    if show:
        _append_stat(host, {"ev": "notice", "res": "page"})
    return 200, {"ok": True, "show": show}


def count_denied(route):
    """Origin 必須の POST を Origin なしで断った回数を数だけ数える（M0 の警告の材料）。ファイルへは裏の作り直しで足す。"""
    kind = "boss" if isinstance(route, str) and route.startswith(BOSS_PREFIX) else "other"
    with _LOCK:
        _DENIED[kind] += 1


def _flush_denied(host):
    """数えた拒否のうち、まだ書いていない分を state.json の strictDenied へ足す（数だけ）。"""
    with _LOCK:
        pending = {k: _DENIED[k] - _DENIED_SAVED[k] for k in _DENIED}
    if not any(pending.values()):
        return

    def change(old):
        state = _json_dict(old)
        denied = state.get("strictDenied") if isinstance(state.get("strictDenied"), dict) else {}
        for kind, n in pending.items():
            base = denied.get(kind)
            base = base if type(base) is int and base >= 0 else 0
            denied[kind] = base + n
        state["v"] = VERSION
        state["strictDenied"] = denied
        return json.dumps(state, ensure_ascii=False, separators=(",", ":"))

    if _rmw(host, "state.json", change):
        with _LOCK:
            for kind, n in pending.items():
                _DENIED_SAVED[kind] += n


def _json_dict(text):
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _append_stat(host, rec):
    """stats.jsonl に 1 行足す（14 日より古い行と、上限を超えた古い行を落とす）。書けたら True。"""
    now = host["now"]()
    line = json.dumps({"v": VERSION, "ts": int(now), **rec}, ensure_ascii=True, separators=(",", ":"))

    def change(old):
        keep = []
        for raw in (old or "").splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and _is_num(row.get("ts")) and 0 <= now - row["ts"] <= STATS_KEEP:
                keep.append(raw)
        keep.append(line)
        size = sum(len(raw) + 1 for raw in keep)
        while size > STATS_MAX and len(keep) > 1:
            size -= len(keep.pop(0)) + 1
        return "".join(raw + "\n" for raw in keep)

    return _rmw(host, "stats.jsonl", change)


# ── 見回りの tick（R143-S1a-3）──────────────────────────────────────────────────────
# office_server._watch_once（60 秒）の最後から独立の try/except で呼ばれる。判断だけ（時刻・止め方・済みの印）＝子を起こさない・
# AI を呼ばない。朝: 窓 [朝の時刻, ＋4 時間) の最初の巡回で 1 回＝夜の控えの再現を数えて stats.jsonl へ・件数だけの通知（何も無ければ
# 鳴らさない・07:00 より前は音なし）。夜: 22 時・2 時の窓の最初の巡回で 1 回＝名簿の返事待ちの印（sid の SHA-1 の先頭 8 桁）だけを
# stats.jsonl へ。最初の発話の時刻: 毎週月曜の最初の巡回（と、まだ無い・7 日より古いとき）に裏の 1 本で数え直し、日ごとの分だけを
# state.json へ。夕（19:30）は brief の schedule に出すだけ（AI の回は後の段）。済みの印は state.json の slots（とメモリ）。

def tick(host, now_local):
    """見回りの 1 回。now_local はローカルの時刻（datetime）。返す: この周にしたことの固定の語の並び（試験と診断用）。
    OFFICE_BOSS=0・設定 boss.enabled:false・付いていない持ち物では何もしない。"""
    if not enabled() or not attached(host):
        return []
    host = _host()
    if host is None or not _config_on(host):
        return []
    now = host["now"]()
    minute = now_local.hour * 60 + now_local.minute
    day = now_local.strftime("%Y-%m-%d")
    state = _state(host)
    done = _notice_due(host, now)            # 頁が引き取らなかった知らせを Mac の通知へ戻す
    if _first_speech_due(state, now, now_local) and _start_first_speech(host, now):
        done.append("first-speech")
        state = _state(host)                 # 同期の起こし方（試験）なら数え直しの結果を読む
    with _LOCK:
        counting = _STATE["speechRunning"]
    for slot, lo, hi in NIGHT_SLOTS:
        key = f"{day}-{slot}"
        if lo <= minute < hi and not _slot_done(state, key):
            done.append(_night(host, now, slot, key))
    if counting and not _speech_days(state):
        return done + ["morning-wait"]       # 初めての数え直しの最中＝既定の 07:00 で先走らない（次の巡回で決める）
    lang = _safe("lang-unreadable", host["lang"])
    sched = morning_schedule(_safe("config-unreadable", host["config"]), state, lang if lang in LANGS else "ja")
    am, key = _hhmm_min(sched["am"]), f"{day}-am"
    if am <= minute < am + MORNING_WINDOW and not _slot_done(state, key):
        done += _morning(host, now, minute, key, state)
        return done                          # 朝を出した周は発話を照会しない（報告の後の発話はまだ無い）
    ring = f"{day}-ring"
    if minute < RING_UNTIL and _slot_result(state, key) == "quiet" and not _slot_done(state, ring):
        done += _ring(host, now, ring, state, _midnight(now_local))
    return done


def daily_prose(host):
    """日報（18 時）の冒頭に足す文（brief の prose と同じ関数・数と固定の語だけ）。止めている・付いていない・作れないなら []。"""
    if not enabled() or not attached(host):
        return []
    host = _host()
    if host is None or not _config_on(host):
        return []
    now = host["now"]()
    try:
        return list(build_brief(collect(host, now), now)["prose"])
    except Exception as exc:                  # 日報は文が無くても出す（理由コードだけ）
        _log("daily-error", exc)
        return []


def _state(host):
    """state.json の中身（無い・読めなければ {}・書く側は _rmw の中で読み直す）。"""
    try:
        return _json_dict(_read(host, "state.json"))
    except (OSError, ValueError) as exc:
        _log("state-unreadable", exc)
        return {}


def _slot_done(state, key):
    with _LOCK:
        if key in _SLOTS:
            return True
    slots = state.get("slots") if isinstance(state.get("slots"), dict) else {}
    return key in slots


def _slot_result(state, key):
    """済みの印の値（メモリが先・無ければ state.json の slots・無ければ None）。"""
    with _LOCK:
        if key in _SLOTS:
            return _SLOTS[key]
    slots = state.get("slots") if isinstance(state.get("slots"), dict) else {}
    return slots.get(key)


def _opened_since(host, since):
    """since（朝の報告の時刻）の後に報告を開いた印（stats.jsonl の ev=open）があるか。読めなければ None（鳴らさない側＝次の周で見直す）。"""
    try:
        text = _read(host, "stats.jsonl")
    except OSError as exc:
        _log("stats-unreadable", exc)
        return None
    for raw in (text or "").splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("ev") == "open" and _is_num(row.get("ts")) and row["ts"] >= since:
            return True
    return False


def _ring(host, now, key, state, midnight):
    """関所 M1 の後（本人 2026-11-29「発話の時に 1 回鳴らす」）: 朝の通知が音なし（07:00 より前）だった日に、報告の後の最初の人の発話を
    見たら 1 回だけ音ありで知らせ直す（文は朝と同じ関数・その時の数・何も無ければ鳴らさない）。報告の後に開いていれば鳴らさない。
    照会は持ち物の session_meta("humanSince") だけ（前の照会より後に更新された記録の末尾だけ）。印は state.json の slots の <日>-ring。
    基準は今日の報告の時刻だけ（lastReportAt が今日の 0 時より前＝前の日の報告なら照会しない）。"""
    since = state.get("lastReportAt")
    if not _is_num(since) or not midnight <= since <= now:
        return []
    opened = _opened_since(host, since)
    if opened is None:
        return ["ring-wait"]
    if opened:
        return _ring_done(host, key, "opened")
    with _LOCK:
        scan = _STATE["ringScan"]
    after = since
    if isinstance(scan, tuple) and scan[0] == since and since <= scan[1] <= now:
        after = max(since, scan[1] - RING_OVERLAP)
    got = _safe("ring-unreadable", host["session_meta"], "humanSince", now, {"since": int(since), "after": after})
    if not (isinstance(got, dict) and got.get("ok") is True):
        return ["ring-wait"]                 # 照会できない周は鳴らさない（前の照会の時刻も進めない＝次の周で同じ所から）
    if got.get("unreadable") == 0:           # 読めない記録があった周は照会の時刻を進めない（その記録の発話を次の周も拾える）
        with _LOCK:
            _STATE["ringScan"] = (since, now)
    if not (_is_num(got.get("at")) and since <= got["at"] <= now):
        return []                            # まだ話していない
    try:
        report = morning_report(collect(host, now), now)
    except Exception as exc:                  # 数が作れない回は鳴らさない（印は error＝同じ日に何度も試さない）
        _log("ring-error", exc)
        return _ring_done(host, key, "error")
    if report is None:
        return _ring_done(host, key, "silent")
    again = _opened_since(host, since)       # 照会と数の間に開いた（別の要求のスレッド）＝鳴らさない
    if again is not False:
        return _ring_done(host, key, "opened") if again else ["ring-wait"]
    _mark_slot(host, key, "pending")         # 鳴らす前に済みの印（鳴らした直後に常駐が落ちても、作り直した常駐が同じ日に二度鳴らさない）
    try:
        _send(host, key, report, False, since)
    except Exception as exc:                  # 通知の口が落ちても同じ日に出し直さない
        _log("notify-error", exc)
        return _ring_done(host, key, "notify-error")
    return _ring_done(host, key, "sent")


def _send(host, key, report, quiet, since):
    """知らせを 1 件渡す（本人 2026-12-01「押したら開く通知に替える」）。押すとボスが開く頁が PAGE_FRESH 秒の内に取りに来ていれば、
    その頁へ渡して引き取りを待つ（NOTICE_WAIT 秒・過ぎたら _notice_due が Mac の通知へ戻す）→ "page"。来ていなければ今まで通り
    持ち物の notify（Mac の通知・押しても画面は開かない）→ "mac"。notify の例外は呼び手へ（印は呼び手が付ける）。
    since＝報告の時刻（この後に報告を開いていたら、引き取り・戻しの時に知らせない）。見直し 1 回目: 頁の鮮度と待つ時間は渡す瞬間の
    時計で計る（巡回の始めの時刻だと、数えている間に来た頁を古いと見る）・引き取られていない前の知らせ（朝）を新しい知らせ（鳴らし直し＝
    同じ文の音あり）が置き換えた回は数の記録 `{ev:"notice", res:"replaced"}`。"""
    now = host["now"]()
    with _LOCK:
        seen, before = _STATE["pageAt"], _STATE["notice"]
        page = _is_num(seen) and 0 <= now - seen < PAGE_FRESH
        if page:
            _STATE["notice"] = {"id": key, "title": report[0], "body": report[1], "quiet": quiet is True,
                                "since": since, "until": now + NOTICE_WAIT}
    if not page:
        host["notify"](report[0], report[1], quiet=quiet)
        return "mac"
    if before is not None:
        _append_stat(host, {"ev": "notice", "res": "replaced"})
    return "page"


def _notice_due(host, now):
    """頁が待つ時間の内に引き取らなかった知らせを Mac の通知で出す（tick の最初・1 回だけ）。数の記録 `{ev:"notice", res}`
    （mac／notify-error）。引き取りと同じロックで取り外す＝同じ知らせを頁と Mac の両方で出さない。"""
    with _LOCK:
        note = _STATE["notice"]
        if note is None or now < note["until"]:
            return []
        _STATE["notice"] = None
    if _opened_since(host, note["since"]) is True:   # 待っている間に報告を開いた＝戻さない（読めなければ知らせる側）
        _append_stat(host, {"ev": "notice", "res": "opened"})
        return ["notice-opened"]
    try:
        host["notify"](note["title"], note["body"], quiet=note["quiet"])
        result = "mac"
    except Exception as exc:                  # 戻しても出せない＝出し直さない（理由コードだけ）
        _log("notify-error", exc)
        result = "notify-error"
    _append_stat(host, {"ev": "notice", "res": result})
    return [f"notice-{result}"]


def _ring_done(host, key, result):
    """鳴らし直しの印（slots の <日>-ring）と数の記録の 1 行（`{ev:"ring", res}`＝次の関所で鳴らし直しの時刻と開いた時刻を並べる材料）。"""
    _mark_slot(host, key, result)
    _append_stat(host, {"ev": "ring", "res": result})
    return [f"ring-{result}"]


def _mark_slot(host, key, result, **more):
    """済みの印（メモリと state.json の slots・新しい方から SLOTS_KEEP 個）。書けなくてもメモリで同じ常駐の中の二重を止める。"""
    with _LOCK:
        _SLOTS[key] = result
        while len(_SLOTS) > SLOTS_KEEP:
            _SLOTS.pop(next(iter(_SLOTS)))

    def change(old):
        state = _json_dict(old)
        slots = state.get("slots") if isinstance(state.get("slots"), dict) else {}
        slots[key] = result
        state["slots"] = {k: slots[k] for k in sorted(slots)[-SLOTS_KEEP:]}
        state["v"] = VERSION
        state.update(more)
        return json.dumps(state, ensure_ascii=False, separators=(",", ":"))

    return _rmw(host, "state.json", change)


def _midnight(now_local):
    """now_local のその日の 0 時（epoch 秒・夏時間も time.mktime に任せる）。"""
    return time.mktime((now_local.year, now_local.month, now_local.day, 0, 0, 0, 0, 0, -1))


def _first_speech_due(state, now, now_local):
    """最初の発話の時刻を数え直す番か: まだ無い・7 日より古い・時計が戻った・月曜の最初の巡回（その日の 0 時より前に数えた物）。"""
    block = state.get("firstSpeech") if isinstance(state.get("firstSpeech"), dict) else {}
    at = block.get("at")
    if not _is_num(at) or at > now or now - at >= FIRST_SPEECH_MAX_AGE:
        return True
    return now_local.weekday() == 0 and at < _midnight(now_local)


def _start_first_speech(host, now):
    """数え直しを裏で 1 本だけ起こす（失敗の後は FIRST_SPEECH_RETRY 秒あける）。OFFICE_HOME の注入（試験・dev）で起こし方を差して
    いなければ起こさない（裏のスレッドを勝手に起こさない）。"""
    with _LOCK:
        if _STATE["speechRunning"] or _STATE["host"] is not host:
            return False
        if os.environ.get("OFFICE_HOME") and not _STATE["injected"]:
            return False
        tried = _STATE["speechTriedAt"]
        if tried is not None and 0 <= now - tried < FIRST_SPEECH_RETRY:
            return False
        _STATE["speechRunning"], _STATE["speechTriedAt"] = True, now
        spawn = _STATE["spawn"]
    try:
        spawn(lambda: _first_speech_job(host, now))
        return True
    except Exception as exc:                  # 裏を起こせない＝次の試しを待つ（見回りは止めない）
        with _LOCK:
            _STATE["speechRunning"] = False
        _log("spawn-failed", exc)
        return False


def _first_speech_job(host, now):
    """裏の 1 本: 日ごとの最初の人の発話を数え直し、日ごとの分だけを state.json の firstSpeech へ（本文・会話の id は書かない）。"""
    try:
        got = host["session_meta"]("firstSpeech", now, FIRST_SPEECH_DAYS)
        days = got.get("days") if isinstance(got, dict) else None
        if not isinstance(days, dict):
            raise ValueError("bad first speech")
        clean = _speech_days({"firstSpeech": {"days": days}})
        keep = {day: clean[day] for day in sorted(clean)[-FIRST_SPEECH_DAYS:]}

        def change(old):
            state = _json_dict(old)
            state["v"] = VERSION
            state["firstSpeech"] = {"at": int(now), "days": keep}
            return json.dumps(state, ensure_ascii=False, separators=(",", ":"))

        _rmw(host, "state.json", change)
    except Exception as exc:                  # 数えられなくても見回りは止めない（理由コードだけ）
        _log("first-speech-error", exc)
    finally:
        with _LOCK:
            _STATE["speechRunning"] = False


def _night_ids(office):
    """名簿（employees の写し）の返事待ち（office_timeline.roster_finished を写しに付けた rosterFinished）の会話の印だけ。"""
    rows = [row for row in _list((office or {}).get("employees")) if isinstance(row, dict)]
    return sorted({row["sid8"] for row in rows
                   if row.get("rosterFinished") is True and row.get("vendor", "claude") == "claude"
                   and isinstance(row.get("sid8"), str) and _SID8.fullmatch(row["sid8"])})


def _night(host, now, slot, key):
    """夜の控え: 名簿の返事待ちの印（sid の SHA-1 の先頭 8 桁）と数だけを stats.jsonl へ 1 行（sid の全体・名前・本文は書かない）。"""
    office = _safe("office-unreadable", host["office"])
    if not isinstance(office, dict):
        _mark_slot(host, key, "unreadable")
        return f"night-{slot}-unreadable"
    ids = _night_ids(office)
    ok = _append_stat(host, {"ev": "night", "slot": slot, "n": len(ids), "ids": ids})
    _mark_slot(host, key, "ok" if ok else "write-failed")
    return f"night-{slot}"


def _replay(host, now, state):
    """朝: まだ数えていない夜の控え（REPLAY_LOOKBACK より新しい物）ごとに、今の返事待ちが再現した数を stats.jsonl へ 1 行
    （独立の正解・数だけ）。数えた所まで state.json の replayedUpTo に印。"""
    upto = state.get("replayedUpTo") if _is_num(state.get("replayedUpTo")) else 0
    snaps = []
    for raw in (_read(host, "stats.jsonl") or "").splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("ev") == "night" and _is_num(row.get("ts"))
                and upto < row["ts"] <= now and now - row["ts"] <= REPLAY_LOOKBACK and isinstance(row.get("ids"), list)):
            snaps.append(row)
    if not snaps:
        return []
    office = _safe("office-unreadable", host["office"])
    employees = [row for row in _list((office or {}).get("employees")) if isinstance(row, dict)]
    slots = {name for name, _lo, _hi in NIGHT_SLOTS}
    done = []
    for snap in snaps:
        got = _safe("replay-unreadable", host["session_meta"], "replay", now,
                    {"at": snap["ts"], "ids": [i for i in snap["ids"] if isinstance(i, str)], "employees": employees})
        got = got if isinstance(got, dict) else {}
        rec = {"ev": "replay", "slot": snap.get("slot") if snap.get("slot") in slots else "", "at": int(snap["ts"]),
               "ok": got.get("ok") is True, "why": got.get("why") if got.get("why") in FIN_WHY else ""}
        rec.update({k: got[k] for k in REPLAY_KEYS if type(got.get(k)) is int and got[k] >= 0})
        eligible = rec.get("eligible")
        rec["ratio"] = round(rec.get("reproduced", 0) / eligible, 3) if rec["ok"] and eligible else None
        _append_stat(host, rec)
        done.append("replay")
    latest = max(snap["ts"] for snap in snaps)

    def change(old):
        saved = _json_dict(old)
        saved["v"] = VERSION
        saved["replayedUpTo"] = max(latest, saved["replayedUpTo"]) if _is_num(saved.get("replayedUpTo")) else latest
        return json.dumps(saved, ensure_ascii=False, separators=(",", ":"))

    _rmw(host, "state.json", change)
    return done


def _morning(host, now, minute, key, state):
    """朝の 1 回: 夜の控えの再現を書き、件数だけの通知（沈黙の決まり・07:00 より前は音なし）。済みの印と前回の報告の時刻を残す。"""
    done = []
    try:
        done += _replay(host, now, state)
    except Exception as exc:                  # 再現が数えられなくても朝の通知は出す（理由コードだけ）
        _log("replay-error", exc)
    try:
        report = morning_report(collect(host, now), now)
    except Exception as exc:                  # 数が作れない朝は鳴らさない（印は error＝同じ朝に何度も試さない）
        _log("morning-error", exc)
        _mark_slot(host, key, "error")
        return done + ["morning-error"]
    if report is None:
        result = "silent"
    else:
        quiet = minute < QUIET_BEFORE
        result = "quiet" if quiet else "sent"
        try:
            _send(host, key, report, quiet, int(now))   # 基準は lastReportAt と同じ秒
        except Exception as exc:              # 通知の口が落ちても同じ朝に出し直さない（印は付ける＝毎分の出し直しと二重を作らない）
            _log("notify-error", exc)
            result = "notify-error"
    _mark_slot(host, key, result, lastReportAt=int(now))
    return done + [f"morning-{result}"]


# ── ファイル（~/.claude/office_boss/ の下だけ・書き手は _atomic_write の 1 本）──────────────────

def _folder(host):
    """~/.claude/office_boss（0700）。無ければ作る（書くときだけ呼ぶ）。リンクのフォルダは使わない。"""
    folder = Path(host["home"]()) / ".claude" / "office_boss"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = os.lstat(str(folder))
    if not stat.S_ISDIR(info.st_mode):
        raise OSError("boss folder is not a directory")
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(folder), 0o700)
    return folder


def _path(host, name):
    if name not in FILES:
        raise ValueError("unknown boss file")
    return Path(host["home"]()) / ".claude" / "office_boss" / name


def _read(host, name):
    """ボスのファイルを読む（無ければ None）。リンク・FIFO は開かない・通常のファイルだけ・READ_MAX まで。
    在るのに読めないときは OSError（無いと同じにしない＝上書きしない）。"""
    path = _path(host, name)
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > READ_MAX:
            raise OSError("boss file is not readable")
        chunks, left = [], READ_MAX + 1
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 16))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        if len(data) > READ_MAX:
            raise OSError("boss file is too large")
        return data.decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def _atomic_write(host, name, text):
    """決まった名前のファイルを原子的に置き換える（0600・同じフォルダの一時ファイル → rename＝リンクを辿らない）。
    ボスの書き込みはここだけ。"""
    path = _path(host, name)
    folder = _folder(host)
    fd, tmp = tempfile.mkstemp(prefix="." + name + ".", suffix=".tmp", dir=str(folder))
    done = False
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(text.encode("utf-8"))
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        os.replace(tmp, str(path))
        done = True
    finally:
        if not done:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _rmw(host, name, change):
    """ロックの中で 読む → change(今の中身 or None) → 置き換える。書けたら True（失敗は理由コードだけ・False）。"""
    try:
        folder = _folder(host)
        with office_common.file_flock(folder / name):
            new = change(_read(host, name))
            _atomic_write(host, name, new)
        return True
    except (OSError, ValueError) as exc:
        _log("write-failed", exc)
        return False


def _log(code, exc=None):
    """固定の理由コードだけを標準エラーへ（同じコードは LOG_EVERY 秒に 1 回）。例外は種類の名前だけ（文は出さない）。"""
    now = time.monotonic()
    with _LOG_LOCK:
        last = _LOGGED.get(code)
        if last is not None and now - last < LOG_EVERY:
            return
        _LOGGED[code] = now
    kind = f" {type(exc).__name__}" if exc is not None else ""
    print(f"office_boss: {code}{kind}", file=sys.stderr, flush=True)
