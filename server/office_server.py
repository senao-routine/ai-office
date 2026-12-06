#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AIオフィス — このMacで動いている Claude Code セッションを
「AI社員が働くドット絵オフィス」としてライブ表示するローカルサーバー。

データ源: ~/.claude/projects/<プロジェクト>/<セッションID>.jsonl
  各セッションが作業するたび追記されるトランスクリプト。末尾を読み
  「いま何をしているか（実行中: git push / 編集中: xxx.py / 考え中…）」を推定する。
  外部送信なし・読み取りのみ・完全ローカル。

指示出し（📨 指示センター）:
  左パネルから社員(セッション)宛に指示を投函 → ~/.claude/office_inbox/<session>.json
  へ書き込み → グローバル Stop hook（~/.claude/hooks/office-inbox-wait.sh・asyncRewake）が
  それを検知してセッションを起こし、指示がモデルに届く。
  待機中のセッションなら数秒以内・作業中ならターン終了直後に配達される。
  送信履歴は ~/.claude/office_inbox/_history.json（配達済みかどうかも画面に表示）。

起動:  python3 "AI Office/server/office_server.py"   # → http://localhost:4780
停止:  Ctrl+C
表示名・担当のカスタマイズ: office_config.json（正本は OFFICE_DATA 配下。P4常駐インストール後は
  ~/Library/Application Support/AIOffice/data/office_config.json・未インストールなら同フォルダ）
"""
import ast
import base64
import binascii
import collections
import copy
from datetime import datetime, timedelta
import errno
import hashlib
import hmac
import importlib
import json
import os
import queue
import re
import secrets
import shutil
import socket
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote


def _load_office_events():
    """D6 の任意アダプタ。未同梱なら従来の状態推定だけを使う。"""
    try:
        return importlib.import_module("office_events")
    except ModuleNotFoundError as exc:
        if exc.name != "office_events":
            raise
        return None


try:
    import office_common
    import office_version
    import projects_index
    import status_board
    import openclaw_source
    import office_actions
    import dialog_seal      # R87: 封書（stdlib のみ）
    import office_term      # R100-1a: スマホのターミナル画面の行（純関数）
    import office_approve   # R100-1b: スマホから許可（パスキーの検証・期限つき ON・登録）
    import approval_policy  # R142-S1-0: 掲示の段を Mac の ask に写す（phone_approvable＝hook・daemon と同じ 1 本）
    import office_funnel    # R142-S1-0 ②: 画面の計器（~/.claude/office_funnel.jsonl・表と度数の枠の正本）
    import source_claude_bg
    import source_procs     # R144-M3-S1a: プロセスの木（ps）・候補・登録簿の読み（観測だけ）
    import session_identity  # R144-M3-S1a: 場所の札（where_label・純関数）
    import office_identity  # R144-M3-S1a: 観測の数（~/.claude/office_identity_stats.json・数だけ）
    import office_hosts     # R142-S3a: 置き場の地図（会話と tmux の pane を pid で結ぶ・読むだけ・office_json に載せない）
    import source_codex
    import office_timeline
    import office_pty       # R99: コックピットの本物の端末（stdlib のみ・出力はどこにも保存しない）
    import office_tools     # R144-M3-S2a: 起動の旗の正本（表 ui/core/tools.json・旗の許可リスト 1 つ）
    import office_proc      # R144-M3-S1a: 子を起こす共通の口（S2a は CLI の --version だけ）
    import office_diag      # R105: β の診断情報（数と状態だけ）
    import office_door      # R126: 出勤の口（常駐 Bot・スクリプト＝vendor "bot" の行・台帳と状態はファイル）
    import office_boss      # R143-S1a-2: ボスの常時のまとめ（AI なし・office_json に載せない・import では何も作らない）
    import office_waits     # R147 V2-a: 待ちの札の口と待ちの理由（読むだけ・契約= docs/waits.md）
    office_events = _load_office_events()
except ModuleNotFoundError:  # importlibでファイルを直接読む既存テスト向け
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import office_common
        import office_version
        import projects_index
        import status_board
        import openclaw_source
        import office_actions
        import dialog_seal      # R87: 封書（stdlib のみ）
        import office_term
        import office_approve
        import approval_policy
        import office_funnel
        import source_claude_bg
        import source_procs
        import session_identity
        import office_identity
        import office_hosts
        import source_codex
        import office_timeline
        import office_pty
        import office_tools
        import office_proc
        import office_diag
        import office_door
        import office_boss
        import office_waits
        office_events = _load_office_events()
    finally:
        del sys.path[0]

HERE = Path(__file__).resolve().parent          # AI Office/server
ROOT = HERE.parent                               # AI Office/


# OFFICE_HOME はテスト用の注入口（未指定なら実HOME）。~/.claude 配下を読む
_HOME = Path(os.environ.get("OFFICE_HOME", str(Path.home())))
# OFFICE_DATA = config+assets の置き場（P4常駐: ~/Library/Application Support/AIOffice/data を
# 指すことで dev/daemon が同一データを読む＝分岐しない）。未設定なら ROOT＝完全後方互換
DATA = Path(os.environ.get("OFFICE_DATA", str(ROOT)))
PROJECTS = _HOME / ".claude" / "projects"
INBOX = _HOME / ".claude" / "office_inbox"
HISTORY_FILE = INBOX / "_history.json"
# R42.5: oc-宛（OpenClaw・別Mac社員）の転送待ちoutbox。relay_agent が署名して中継の
# site=macmini キューへ運び、mini側 tools/openclaw_agent.py が受ける（office_inboxとは別系統）
OC_OUTBOX = _HOME / ".claude" / "office_oc_outbox"
# R86-H: PermissionRequest フック（hooks/office-approval-wait.sh）の掲示板。
# <session>.json = いま実際に聞かれていること（フックが書き、フックが消す）
# <session>.reply.json = こちらからの回答（office_server / relay_agent が書き、フックが取る）
APPROVALS = _HOME / ".claude" / "office_approvals"
DEVICES_FILE = _HOME / ".claude" / "office_devices.json"   # P3: スマホ端末台帳(600・secret平文)
# b4-mac: 端末ごとの「最後に使った時刻」。書くのは署名を検証した relay_agent（別プロセス）だけ＝秘密の台帳とは
# 別のファイルにする（台帳を 2 プロセスで読み書きすると、失効の直後に古い写しで上書きして失効を取り消しうる）。
DEVICES_SEEN_FILE = _HOME / ".claude" / "office_devices_seen.json"
# R97: 「同時に何人居たか」の最大値。オフィスの広さ（机の数＝ティア）はこれで決まる。
# これまで**ブラウザの localStorage にしか無かった**ので、別のブラウザで開く・保存領域が消える
# といったことで部屋が縮んで見えた（本人の報告「机がだいぶ無くなっている」）。
# 不変条件 #9「office_json に載せる状態は必ずファイルに落とす」に従ってここに持つ。
PEAK_FILE = _HOME / ".claude" / "office_peak.json"
PORT = 4780
SHOW_WINDOW = int(os.environ.get("OFFICE_SHOW_WINDOW", 3 * 3600))  # 3時間以内に動いたセッションを「出勤中」として表示（R23.5退勤早期化・verify.shカナリア/works watchdogの窓と同期）
# R79: inbox の指示の寿命。表示窓と同じにして「画面に出ているのに届かない」を作らない。
INBOX_TTL = float(os.environ.get("OFFICE_INBOX_TTL", SHOW_WINDOW))
TAIL_BYTES = 80_000
TASK_TAIL_BYTES = 8 * 1024 * 1024   # R64: 初回窓。以降は増分読みなのでコストは初回のみ
CACHE_SEC = 2.0
DEFAULT_OFFICE_NAME = "AIオフィス"


TOOL_VERB = {
    "Bash": "実行中", "Edit": "編集中", "Write": "執筆中", "Read": "読込中",
    "Grep": "調査中", "Glob": "調査中", "Explore": "調査中",
    "WebFetch": "リサーチ中", "WebSearch": "リサーチ中",
    # R106（plan.md #22）: 「部下」は用語統一（プロジェクト/セッション/サブエージェントの3語）の禁止語。
    # EN の "briefing agents" に合わせ、依頼先を指す中立語へ。
    "Task": "サブエージェントに指示中", "Agent": "サブエージェントに指示中", "Workflow": "部隊を編成中",
    "Skill": "スキル実行中", "AskUserQuestion": "質問中(返答待ち)",
    "TodoWrite": "段取り整理中", "NotebookEdit": "編集中", "Artifact": "ページ制作中",
}
TOOL_VERB_EN = {
    "Bash": "running", "Edit": "editing", "Write": "writing", "Read": "reading",
    "Grep": "researching", "Glob": "researching", "Explore": "researching",
    "WebFetch": "researching", "WebSearch": "researching",
    "Task": "briefing agents", "Agent": "briefing agents", "Workflow": "orchestrating",
    "Skill": "running a skill", "AskUserQuestion": "asking (needs reply)",
    "TodoWrite": "planning", "NotebookEdit": "editing", "Artifact": "building a page",
}

# R42.2d 言語＝オフィス全体設定（config "lang" > OFFICE_LANG env は逆＝env優先・既定 ja）。
# verb/feed/disp はサーバー生成で PC/PWA/Push が同一スナップショットを共有するため、
# クライアント毎でなくサーバー正本の1言語に揃える。_LANG は scan_office が毎スキャン更新。
LANGS = ("ja", "en")
_LANG = "ja"


def office_lang(config=None):
    """解決順= OFFICE_LANG env > config "lang" > OSロケール(en系のみ) > 既定 ja。不正値は ja。
    ロケール段は R50提案2c: 英語圏のクリーンcloneが設定なしで英語になる（launchd 等
    ロケールenvが無い環境では従来どおり ja）。"""
    raw = os.environ.get("OFFICE_LANG")
    if raw is None or not str(raw).strip():
        cfg = config if isinstance(config, dict) else load_config()
        raw = cfg.get("lang")
    if raw is None or not str(raw).strip():
        loc = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES")
               or os.environ.get("LANG") or "")
        if str(loc).strip().lower().startswith("en"):
            raw = "en"
    val = str(raw or "").strip().lower()
    return val if val in LANGS else "ja"


def L(ja, en):
    """サーバー生成文字列の言語分岐（_LANG参照・scan_office 配下で使う）。"""
    return en if _LANG == "en" else ja


def L_now(ja, en):
    """scan外の応答経路（403文言等）用: その場で office_lang() を解決する。
    _LANG は scan_office が更新するため、scanが一度も走っていない経路（?demo=1 のみ閲覧等）
    では鮮度が保証されない＝ここでは都度解決する（R50提案2c・新UI i18nカナリアが検出）。"""
    return en if office_lang() == "en" else ja


DEFAULT_OFFICE_NAME_EN = "AI Office"


def default_office_name(lang):
    return DEFAULT_OFFICE_NAME_EN if lang == "en" else DEFAULT_OFFICE_NAME


def nfc(s):
    return unicodedata.normalize("NFC", s or "")


def config_file():
    # OFFICE_CONFIG はテスト用の注入口（未指定なら OFFICE_DATA 配下＝daemon/devで同一正本）
    return Path(os.environ.get("OFFICE_CONFIG", str(DATA / "office_config.json")))


def _finish_config(config):
    """読めた設定（JSON の根）の後処理の 1 か所（load_config と走査の道が共有）: 辞書なら officeName の既定を足して返す・辞書でなければ None。"""
    if not isinstance(config, dict):
        return None
    config.setdefault("officeName", default_office_name(office_lang(config)))
    return config


def _default_config():
    """設定が無い・JSON として読めないときの既定（load_config と走査の道が共有）。"""
    return {"officeName": default_office_name(office_lang({})), "projects": {}}


def load_config(outcome=None):
    """office_config.json を読む。無い・JSON として読めない・根が辞書でないときは既定。読めない（権限・入出力）・不完全な UTF-8 は例外のまま。

    R144-M3-S1b（差し戻し 2）: outcome に辞書を渡すと、その 1 回の読みの結果を入れる（state＝missing・ok・broken）。
    返す値と例外は渡さないときと同じ（走査の道 _scan_config が 1 回の読みで、無い・読めた・壊れたを分けるため）。"""
    p = config_file()
    if not p.exists():
        if isinstance(outcome, dict):
            outcome["state"] = "missing"
        return _default_config()
    text = p.read_text(encoding="utf-8")
    try:
        config = _finish_config(json.loads(text))
    except json.JSONDecodeError:
        config = None
    if isinstance(outcome, dict):
        outcome["state"] = "ok" if config is not None else "broken"
    return config if config is not None else _default_config()


AVATAR_MODES = ("session", "project")


def avatar_mode(config=None):
    """R86-A: アバターの粒度。session=1アバター=1セッション（**既定**・ユーザー裁定2026-08-26
    「worksで並走する3〜4セッションを個別に認識したい」）／project=1アバター=1プロジェクト
    （R50-P1の集約表示・旧既定）。env OFFICE_AVATAR_MODE はテスト/一時切替の注入口。不正値=session。"""
    raw = os.environ.get("OFFICE_AVATAR_MODE")
    if raw is None or not str(raw).strip():
        cfg = config if isinstance(config, dict) else load_config()
        raw = cfg.get("avatarMode")
    val = str(raw or "").strip().lower()
    return val if val in AVATAR_MODES else "session"


tail_lines = office_common.tail_lines
_file_flock = office_common.file_flock


def short(s, n):
    s = re.sub(r"\s+", " ", nfc(str(s))).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _question_options(question):
    """AskUserQuestion の選択肢をUI向けの後方互換スキーマへ縮める。"""
    if not isinstance(question, dict) or not isinstance(question.get("options"), list):
        return None
    options = []
    for option in question["options"][:4]:
        if not isinstance(option, dict):
            continue
        label = short(option.get("label") or "", 60)
        if not label:
            continue
        options.append({
            "label": label,
            "desc": short(option.get("description") or "", 120),
        })
    return options or None


def _latest_pending_question(parsed, blocks):
    """未回答 AskUserQuestion のうち最新の tool_use ブロックを返す。

    tool_use_id の無い旧形式は、既存の「最後のAskUserQuestion」判定と互換にする。
    """
    pending = _pending_questions(parsed, blocks)
    return pending[-1] if pending else None


def _pending_questions(parsed, blocks):
    """未回答 AskUserQuestion の tool_use ブロック（古い順）。"""
    questions = []
    by_id = {}
    for event in parsed:
        for block in blocks(event):
            if not isinstance(block, dict):
                continue
            if event.get("type") == "assistant" and block.get("type") == "tool_use" \
                    and block.get("name") == "AskUserQuestion":
                item = {"block": block, "answered": False}
                questions.append(item)
                use_id = block.get("id") or block.get("tool_use_id")
                if use_id:
                    by_id[str(use_id)] = item
            elif event.get("type") == "user" and block.get("type") == "tool_result":
                use_id = block.get("tool_use_id")
                if use_id and str(use_id) in by_id:
                    by_id[str(use_id)]["answered"] = True
    return [item["block"] for item in questions if not item["answered"]]


def _question_shape(pending, title):
    """掲示（ask）の質問に当たる transcript の AskUserQuestion から (問いの数, 複数選択 0/1)。
    掲示は 1 問目の文（hook が空白を畳んで 200 字に切る）しか持たない＝その文で古い順に照合する。
    決まらなければ None（サブエージェントの質問は親の transcript に無い）＝スマホは従来の形のまま。"""
    norm = lambda x: " ".join(nfc(str(x or "")).split())    # noqa: E731  掲示の title は nfc 済み（short）＝両側をそろえる
    want = norm(title).rstrip("…")[:40]
    for block in pending or []:
        try:
            qs = block["input"]["questions"]
            if not isinstance(qs, list) or not qs or not isinstance(qs[0], dict):
                continue
            head = norm(qs[0].get("question") or qs[0].get("header") or "質問")
        except (KeyError, TypeError):
            continue
        if want and head.startswith(want):
            multi = any(isinstance(q, dict) and q.get("multiSelect") is True for q in qs)
            return min(len(qs), 99), 1 if multi else 0
    return None


def _question_text(block, fallback=""):
    """AskUserQuestion ブロック → 質問文＋選択肢ラベル連結（120字cap）。"""
    try:
        q = block["input"]["questions"][0]
        opts = " / ".join(o.get("label", "") for o in q.get("options", []))
        return short(q.get("question", "") + (f"（{opts}）" if opts else ""), 120)
    except (KeyError, IndexError, TypeError):
        return fallback


def describe_tool(name, inp):
    """tool_use → (動詞, 対象) の吹き出しテキスト"""
    verbs = TOOL_VERB_EN if _LANG == "en" else TOOL_VERB
    verb = verbs.get(name, L("作業中", "working"))
    inp = inp or {}
    target = ""
    if isinstance(inp, dict):
        if inp.get("file_path"):
            target = Path(str(inp["file_path"])).name
        elif inp.get("description"):
            target = inp["description"]
        elif inp.get("command"):
            target = inp["command"]
        elif inp.get("pattern"):
            target = inp["pattern"]
        elif inp.get("skill"):
            target = "/" + str(inp["skill"])
        elif inp.get("prompt"):
            target = inp["prompt"]
        elif inp.get("url"):
            target = inp["url"]
        elif inp.get("questions"):
            try:
                target = inp["questions"][0].get("question", "")
            except (IndexError, AttributeError, TypeError):
                target = ""
    if name and name.startswith("mcp__"):
        verb = L("外部ツール操作中", "using an external tool")
        target = name.split("__")[-1]
    return verb, short(target, 42)


_COMMAND_NAME_RE = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")
_SKILL_SAFE_RE = re.compile(r"[^A-Za-z0-9_:-]")


def transcript_event_time(event, fallback):
    """JSONLイベントのtimestampをepoch秒へ変換する。未観測形式はmtimeへ戻す。"""
    raw = event.get("timestamp") if isinstance(event, dict) else None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            pass
    return fallback


def safe_skill_name(value):
    """表示用スキル名。スキル名以外の本文やパスを受け取らない呼び出し側と対にする。"""
    cleaned = _SKILL_SAFE_RE.sub("", str(value))
    return cleaned[:64]


def recent_skill_pairs(events, now, fallback_time):
    """Skill tool_use / command-name の直近30分イベントを (epoch, name) 新しい順で返す。"""
    found = []
    for order, event in enumerate(events):
        if not isinstance(event, dict):
            continue
        event_time = transcript_event_time(event, fallback_time)
        if event_time > now or now - event_time > 30 * 60:
            continue
        content = (event.get("message") or {}).get("content")
        candidates = []
        if event.get("type") == "assistant":
            blocks = content if isinstance(content, list) else []
            candidates.extend(
                block.get("input", {}).get("skill")
                for block in blocks
                if isinstance(block, dict)
                and block.get("type") == "tool_use"
                and block.get("name") == "Skill"
                and isinstance(block.get("input"), dict)
                and isinstance(block.get("input", {}).get("skill"), str)
            )
        elif event.get("type") == "user":
            user_text = content if isinstance(content, str) else ""
            candidates.extend(_COMMAND_NAME_RE.findall(user_text))
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and isinstance(block.get("text"), str):
                        candidates.extend(_COMMAND_NAME_RE.findall(block["text"]))
        for value in candidates:
            name = safe_skill_name(value)
            if name:
                found.append((event_time, order, name))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    pairs = []
    seen = set()
    for event_time, _order, name in found:
        if name in seen:
            continue
        seen.add(name)
        pairs.append((event_time, name))
    return pairs


def recent_skills(events, now, fallback_time):
    """Skill tool_use / command-name の直近30分イベント名を新しい順で最大5件返す。"""
    return [name for _ts, name in recent_skill_pairs(events, now, fallback_time)[:5]]


# tail窓(80KB)からスキル行が流れても30分は表示を保つための、セッション別の見たスキル記憶。
# メモリのみ（daemon再起動でリセット可）。office_json へは名前しか出さない。
_SKILL_MEMORY = {}
_SKILL_WINDOW = 30 * 60


def remembered_skills(session_key, events, now, fallback_time):
    """tail窓で見えたスキルをメモリへ合流し、30分窓の一覧（新しい順・最大5）を返す。"""
    memory = _SKILL_MEMORY.setdefault(session_key, {})
    for event_time, name in recent_skill_pairs(events, now, fallback_time):
        if memory.get(name, float("-inf")) < event_time:
            memory[name] = event_time
    for name in [k for k, ts in memory.items() if now - ts > _SKILL_WINDOW]:
        del memory[name]
    if not memory:
        _SKILL_MEMORY.pop(session_key, None)
        return []
    # 他セッションの失効掃除（閉じたセッションの残骸を溜めない）
    for key in [k for k, entries in _SKILL_MEMORY.items()
                if k != session_key and entries
                and now - max(entries.values()) > _SKILL_WINDOW]:
        _SKILL_MEMORY.pop(key, None)
    ordered = sorted(memory.items(), key=lambda kv: kv[1], reverse=True)
    return [name for name, _ts in ordered[:5]]


# R85-1: /rename のカスタムセッション名。transcript の {"type":"custom-title"} 行は
# ターン境界ごとに追記され「最後の1件が現在値」（実測で全サンプルEOFから20KB以内＝
# tail窓80KBで拾える）。稀に窓から流れても名前がチラつかないよう記憶する（skillsと同じ流儀・
# メモリのみ）。空文字の customTitle は「リネーム解除」として記憶ごと消す。
_TITLE_MEMORY = {}
# R123-A: Claude Code の自動タイトル（{"type":"ai-title"}・Claude アプリの会話名と同じもの）。
# /rename の名前（title）とは別の欄 aiTitle に置く＝名前の無いセッションだけ一覧がこれで見分けられる
#（R122 の一覧で組の見出しと行の名前が同じ「20260714 - ai-office」になっていた）。記憶は title と同じ流儀。
_AI_TITLE_MEMORY = {}


def _remembered_title(session_key, seen, now, mtime, memory=None):
    """tail窓で見た custom-title（memory を渡せば ai-title）を記憶へ合流して現在値を返す。seen=None は「窓に無かった」。"""
    memory = _TITLE_MEMORY if memory is None else memory
    if seen is not None:
        if seen:
            memory[session_key] = [seen, mtime]
        else:
            memory.pop(session_key, None)
    entry = memory.get(session_key)
    if entry:
        entry[1] = max(entry[1], mtime)   # 現役セッションを失効させない
    for key in [k for k, v in memory.items() if now - v[1] > SHOW_WINDOW]:
        memory.pop(key, None)             # 退勤セッションの残骸掃除（表示窓と同期）
    entry = memory.get(session_key)
    return entry[0] if entry else ""


# R86-F: 権限モード（transcript の {"type":"permission-mode"} 行・last-wins）。
# custom-title と同型で、ターン境界ごとに追記される（実測: 行を持つ104本すべてで
# 最終行が EOF から max 32,830B＝TAIL_BYTES 80KB 窓に100%収まる）。
_PERM_MEMORY = {}


def _remembered_perm_mode(session_key, seen, now, mtime):
    """窓に permission-mode 行が無かった周でも直前の値を保つ。窓落ちで「不明」へ落ちると
    ❗の誤検知が復活する（＝R86-Fで直したバグの再発）ので、10行の保険を置く。"""
    if seen:
        _PERM_MEMORY[session_key] = [seen, mtime]
    entry = _PERM_MEMORY.get(session_key)
    if entry:
        entry[1] = max(entry[1], mtime)
    for key in [k for k, v in _PERM_MEMORY.items() if now - v[1] > SHOW_WINDOW]:
        _PERM_MEMORY.pop(key, None)
    entry = _PERM_MEMORY.get(session_key)
    return entry[0] if entry else ""


# ~/.claude/settings.json の permissions.ask（Bash(<接頭辞>:*)）。bypassPermissions でも
# **ask ルール該当だけは聞かれる**（公式docs）＝このMacで本物の承認まちが生まれる唯一の源。
# 実測でも裏づけ: ask該当Bashは p90=6,414秒（git push が1.8時間＝人間待ち）に対し、
# それ以外のBashは p90=14.8秒。ファイルは mtime でキャッシュ（毎スキャンでは読まない）。
_ASK_CACHE = {"mtime": -1.0, "rules": ()}
_ASK_RULE_RE = re.compile(r"^Bash\((.+?):\*\)$")
_CMD_SPLIT = re.compile(r"&&|\|\||;|\n|\|")


def _ask_rules():
    p = _HOME / ".claude" / "settings.json"
    try:
        m = p.stat().st_mtime
    except OSError:
        return ()
    if m != _ASK_CACHE["mtime"]:
        rules = []
        try:
            perm = json.loads(p.read_text(encoding="utf-8")).get("permissions") or {}
            for r in (perm.get("ask") or []):
                mm = _ASK_RULE_RE.match(str(r))
                if mm:
                    rules.append(mm.group(1))
        except (OSError, ValueError, TypeError):
            rules = []
        _ASK_CACHE.update(mtime=m, rules=tuple(rules))
    return _ASK_CACHE["rules"]


def can_prompt(mode, tool, tool_input=None):
    """このツール実行が**人間に聞く可能性があるか**（純関数）。

    R86-F: 従来は「最後が tool_use のまま75秒経過＝承認ダイアログ待ち」と推定していたが、
    それは実際には「ツールが走っている」だけのことが多い（実測: 直近7日の❗159回中95回=60%が誤報。
    ❗はPush/macOS通知/トリアージ最優先/日報のトリガなので実害が大きい）。
    透明性の原則: **聞かれ得ないツールは❗にしない**。
    モード不明（permission-mode 行を持たない7割のセッション・旧CLI・合成フィクスチャ）は
    **従来どおり「聞かれ得る」**＝安全側（default運用のユーザーの中核機能を黙って殺さない）。"""
    if tool == "ExitPlanMode":
        return True                    # プラン承認はどのモードでも聞かれる
    if mode == "dontAsk":
        return False                   # 聞かないモード（事前に許した道具以外は聞かずに拒否する）＝走っているだけ
    if mode != "bypassPermissions":
        return True                    # default/acceptEdits/plan/不明は従来どおり
    if tool != "Bash":
        return False                   # bypass下でBash以外が聞かれることはない
    cmd = str((tool_input or {}).get("command") or "")
    pref = _ask_rules()
    if not pref:
        return False
    return any(part.strip().lstrip("(").strip().startswith(p)
               for part in _CMD_SPLIT.split(cmd) for p in pref)


_TASK_MEMORY = {}
_TASK_WINDOW = 60 * 60
_TASK_MARKERS = ('"TaskCreate"', '"TaskUpdate"', '"todos"')
_TASK_STATUSES = frozenset(("pending", "in_progress", "completed", "deleted"))
_TASK_CREATED_RE = re.compile(
    r"Task\s*#\s*([A-Za-z0-9._-]+)\s+created\s+successfully(?:\s*:\s*(.*))?$",
    re.IGNORECASE,
)


def _task_blocks(event):
    content = (event.get("message") or {}).get("content") if isinstance(event, dict) else None
    return content if isinstance(content, list) else []


def _task_result_text(block):
    content = block.get("content") if isinstance(block, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            item.get("text", "") for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    return ""


# R64: セッションごとの増分読みオフセット {session_key: {"offset": int, "seen": epoch}}。
# 旧実装は毎回「末尾2MB窓」だけを読むため、長大セッション（実測55MB）ではTaskCreateが
# 窓外へ流れてタスクが丸ごと消えた。前回読んだ位置から増分だけ処理して恒久追跡する。
_TASK_TAIL = office_common.IncrementalTail(TASK_TAIL_BYTES)
_TASK_OFFSETS = _TASK_TAIL.offsets


def _pick_task_lines(lines):
    """行リストからタスク関連行だけを軽量に拾う。

    TaskCreateのIDは直後のtool_result本文にしか出ないため、TaskCreate行の
    次の物理行も候補に含める。その他の行はjson.loadsしない。
    """
    if not lines:
        return []
    indexes = set()
    for index, line in enumerate(lines):
        if any(marker in line for marker in _TASK_MARKERS):
            indexes.add(index)
            if '"TaskCreate"' in line and index + 1 < len(lines):
                indexes.add(index + 1)
    return [(index, lines[index]) for index in sorted(indexes)]


def _task_lines(path, session_key=None, now=None):
    """タスク関連行の取得。session_key があれば増分読み:
    初回=末尾TASK_TAIL_BYTES窓・以降=前回オフセットからの新規行のみ。
    オフセットは「最後に読んだ完全行(\\n終端)の直後」＝書き込み途中の不完全行を跨がない。
    末尾の完全行がTaskCreateなら、その行頭で止める（対になるtool_resultが未着のため
    次回まとめて処理する。同一IDの再処理は"set"上書きで冪等）。ファイル縮小はリセット。"""
    reader = _TASK_TAIL if session_key else office_common.IncrementalTail(TASK_TAIL_BYTES)
    reader.initial_bytes = TASK_TAIL_BYTES
    lines = reader.read(path, session_key, now=now,
                        hold_last=lambda line: '"TaskCreate"' in line)
    return _pick_task_lines(lines)


def _fallback_task_id(order, used):
    """TaskCreate結果が壊れている場合の、出現順に基づく安定したID。"""
    candidate = str(order)
    if candidate not in used:
        return candidate
    numeric = [int(value) for value in used if str(value).isdigit()]
    candidate = str(max(numeric, default=0) + 1)
    while candidate in used:
        candidate = str(int(candidate) + 1)
    return candidate


def _task_operations(task_lines, fallback_time):
    """抽出済みJSONLから、時系列のタスク操作を作る。"""
    parsed = []
    for index, line in task_lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            parsed.append((index, event))

    operations = []
    pending_creates = []
    used_ids = set()
    create_order = 0

    def create_task(record, task_id=None, result_subject=""):
        nonlocal create_order
        create_order += 1
        if not task_id:
            task_id = _fallback_task_id(create_order, used_ids)
        task_id = str(task_id)
        used_ids.add(task_id)
        subject = record.get("subject") or result_subject or record.get("activeForm") or ""
        operations.append(("set", task_id, {
            "subject": str(subject),
            "activeForm": str(record.get("activeForm") or ""),
            "status": "pending",
            "ts": record.get("ts", fallback_time),
        }))

    for _index, event in parsed:
        event_time = transcript_event_time(event, fallback_time)
        for block in _task_blocks(event):
            if not isinstance(block, dict):
                continue
            name = block.get("name")
            inp = block.get("input") if isinstance(block.get("input"), dict) else {}
            if event.get("type") == "assistant" and block.get("type") == "tool_use":
                if name == "TaskCreate":
                    pending_creates.append({
                        "use_id": block.get("id") or block.get("tool_use_id"),
                        "subject": inp.get("subject") or "",
                        "activeForm": inp.get("activeForm") or "",
                        "ts": event_time,
                    })
                elif name == "TaskUpdate":
                    status = inp.get("status")
                    if status not in _TASK_STATUSES:
                        continue
                    task_id = inp.get("taskId")
                    if task_id is None or str(task_id) == "":
                        continue
                    task_id = str(task_id)
                    if status == "deleted":
                        operations.append(("delete", task_id, None))
                    else:
                        operations.append(("update", task_id, {
                            "status": status,
                            "activeForm": inp.get("activeForm"),
                            "subject": inp.get("subject"),
                            "ts": event_time,
                        }))
                elif name == "TodoWrite" and isinstance(inp.get("todos"), list):
                    replacement = []
                    for task_index, todo in enumerate(inp["todos"]):
                        if not isinstance(todo, dict):
                            continue
                        status = todo.get("status")
                        if status not in _TASK_STATUSES or status == "deleted":
                            continue
                        replacement.append((str(task_index), {
                            "subject": str(todo.get("content") or ""),
                            "activeForm": str(todo.get("activeForm") or ""),
                            "status": status,
                            "ts": event_time,
                        }))
                    operations.append(("replace", "", replacement))
            elif event.get("type") == "user" and block.get("type") == "tool_result":
                result = _TASK_CREATED_RE.search(_task_result_text(block).strip())
                if not result:
                    continue
                use_id = block.get("tool_use_id")
                pending = next(
                    (item for item in pending_creates if use_id and item.get("use_id") == use_id),
                    None,
                )
                matched = pending is not None
                if pending is None and pending_creates:
                    pending = pending_creates[0]
                if pending is None:
                    continue
                pending_creates.remove(pending)
                create_task(pending, result.group(1) if matched else None, result.group(2) or "")

    for pending in pending_creates:
        # 成功本文が欠けた場合も、出現順の連番で作業を失わない。
        create_task(pending)
    return operations


def _remembered_tasks(session_key, task_lines, now, fallback_time):
    """タスク表を60分だけメモリに保持し、新しく観測した操作を合流する。"""
    memory = _TASK_MEMORY.setdefault(session_key, {})
    for operation, task_id, value in _task_operations(task_lines, fallback_time):
        if operation == "replace":
            memory.clear()
            for replacement_id, replacement in value:
                memory[replacement_id] = replacement
        elif operation == "delete":
            memory.pop(task_id, None)
        elif operation == "set":
            memory[task_id] = value
        elif operation == "update":
            task = memory.setdefault(task_id, {
                "subject": "", "activeForm": "", "status": "pending", "ts": fallback_time,
            })
            for key in ("subject", "activeForm"):
                if value.get(key) not in (None, ""):
                    task[key] = str(value[key])
            task["status"] = value["status"]
            task["ts"] = value["ts"]

    # R64: 剪定は「完了タスクのみ」60分（作業台の掃除）。pending/in_progress は
    # 時間で消さない＝タスク操作が1時間止まっただけで進捗表示が全消えした実測バグの修正。
    # 未完了の無限滞留は TodoWrite の replace とセッション退勤剪定（下）で有界。
    for task_id in [task_id for task_id, task in memory.items()
                    if task.get("status") == "completed"
                    and now - float(task.get("ts", fallback_time)) > _TASK_WINDOW]:
        del memory[task_id]
    # セッション単位の剪定は「最後にスキャンで観測してから SHOW_WINDOW」＝退勤と同期
    # （タスクtsの新旧で消すと、未完了持ちの静かなセッションが道連れになる）
    for key in [key for key in list(_TASK_MEMORY)
                if key != session_key
                and now - (_TASK_OFFSETS.get(key) or {}).get("seen", 0.0) > SHOW_WINDOW]:
        _TASK_MEMORY.pop(key, None)
        _TASK_TAIL.drop(key)
    if not memory:
        _TASK_MEMORY.pop(session_key, None)
        return {}
    return memory


def _work_from_tasks(tasks):
    if not tasks:
        return None
    counts = {status: 0 for status in ("pending", "in_progress", "completed")}
    for task in tasks.values():
        if task.get("status") in counts:
            counts[task["status"]] += 1

    def ordered(status, reverse, active_form=False):
        entries = [
            (index, task) for index, task in enumerate(tasks.values())
            if task.get("status") == status
        ]
        entries.sort(key=lambda item: (float(item[1].get("ts", 0)), item[0]), reverse=reverse)
        return [str((task.get("activeForm") if active_form else task.get("subject"))
                    or task.get("subject") or "") for _index, task in entries]

    return {
        "now": ordered("in_progress", True, active_form=True)[:3],
        "next": ordered("pending", False)[:4],
        "done": ordered("completed", True)[:3],
        "counts": counts,
    }


# ── R86-B: シート会話ビューア ─────────────────────────────────────
# 会話本文を返すのは GET /api/session/dialog（loopback+CSRF配下）だけ。
# office_json には載せない＝中継(push_status)へ乗る経路が構造的に存在しない（R83思想・
# redaction 非依存）。スマホ向けは E2EE 化（R87候補）まで出さない。
# R86-C: 深さは**列挙**（bytes/limit の直接指定は受けない）。サーバーが確保する最大量が
# 閉じた集合になり、UIのバグや将来の経路が巨大読みを要求する事故が構造的に起きない
# （遠隔実行の許可リストと同じ思想）。値は実測で決めた:
#   depth0 2MB … 4〜10ms・実セッション11本の中央値45件（300KBだと中央値6件＝会話が見えない）
#   depth1 8MB … ≤32ms・350本の95%以上がここで全会話を回収（TASK_TAIL_BYTES と同じ天井）
#   depth2 32MB … ≤75ms（現状の最大transcript 18.7MBを全部含む）＝終端
# 件数上限は安全弁（全量読みで400件超は350本中3本だけ）。実効的な制約はバイト側。
DIALOG_DEPTHS = ((2_000_000, 60), (8_000_000, 250), (32_000_000, 1000))
DIALOG_MAX_DEPTH = len(DIALOG_DEPTHS) - 1
DIALOG_TAIL_BYTES, DIALOG_LIMIT = DIALOG_DEPTHS[0]   # 旧名は depth0 の別名として温存
DIALOG_CLAMP = 400              # 1メッセージの最大文字数
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # `.`/`/` を排除＝トラバーサル不能
_DEPTH_RE = re.compile(r"^[0-9]{1,2}$")                 # 非数値/負値/小数は 400


def dialog_from_lines(lines, limit=DIALOG_LIMIT, clamp=DIALOG_CLAMP):
    """transcript行 → [{"role": "user"|"ai", "text": …}]（時系列・末尾limit件）。

    採用: user の文字列content（人間の指示）／user 配列の text ブロック／
          assistant の text ブロック連結／AskUserQuestion（❓質問+選択肢）。
    除外: thinking・tool_use（質問以外）・tool_result・`<`始まりの注入行
          （<local-command-stdout>/<system-reminder> 等。ただし <command-name> は
          「/x-post」の形で1行残す＝何を実行したかは会話の一部）・状態ブロック行・壊れ行。"""
    msgs = []
    for ln in lines:
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict) or d.get("type") not in ("user", "assistant"):
            continue
        content = (d.get("message") or {}).get("content")
        role = "user" if d["type"] == "user" else "ai"
        if role == "user" and isinstance(content, str):
            text = content.strip()
            if not text:
                continue
            if text.startswith("<"):
                m = _COMMAND_NAME_RE.search(text)
                if not m:
                    continue
                text = "/" + m.group(1)
            msgs.append({"role": role, "text": short(text, clamp)})
            continue
        if not isinstance(content, list):
            continue
        parts = []
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and str(b.get("text", "")).strip():
                parts.append(str(b["text"]))
            elif (role == "ai" and b.get("type") == "tool_use"
                    and b.get("name") == "AskUserQuestion"):
                q = _question_text(b)
                if q:
                    parts.append("❓ " + q)
        if parts:
            msgs.append({"role": role, "text": short("\n".join(parts), clamp)})
    return msgs if limit is None else msgs[-limit:]


def dialog_page(lines, depth=0, truncated=False, clamp=DIALOG_CLAMP):
    """R86-C: 1ページ分の会話＋「まだ古いのが在るか」。純関数（I/Oは呼び出し側）。

    hasMore = truncated（バイト窓がファイル先頭に届いていない）or limitHit（件数上限で切った）。
    どちらでもない＝会話の先頭に到達済み＝「もっと見る」を出さない（押せないボタンを作らない）。
    depth は列挙内へ丸める（範囲外の弾きはルート側で400）。"""
    depth = max(0, min(int(depth), DIALOG_MAX_DEPTH))
    _nbytes, limit = DIALOG_DEPTHS[depth]
    msgs = dialog_from_lines(lines, limit=None, clamp=clamp)
    limit_hit = len(msgs) > limit
    return {
        "messages": msgs[-limit:] if limit_hit else msgs,
        "depth": depth,
        "maxDepth": DIALOG_MAX_DEPTH,
        "hasMore": bool(truncated or limit_hit),
        "windowTotal": len(msgs),   # ★この窓の中の総数（会話全体ではない）
    }


# R86-D: 受信待機（Stop hook の office-inbox-wait.sh が生きているか）の判定。
# **心拍方式**: hook が待機ループの毎周 pidfile を touch するので、その mtime の鮮度だけを見る。
# pid の生存確認（os.kill）は使わない — **PID再利用で嘘をつく**（実測: 素朴な判定で
# pidfile 7件中4件が Google Drive の crashpad や login の pid を「待機中」と誤報していた）。
# 心拍なら「今この瞬間そのループが回っている」ことの直接の証拠になり、再利用と無縁。
LISTEN_STALE = float(os.environ.get("OFFICE_LISTEN_STALE", 30))   # hook の interval 5秒の6倍
# 心拍を打たない**旧hook**がまだ待機しているセッション向けの移行フォールバック窓（旧LOOPS=2時間）。
# この窓内に限って pid の生存で補う。PID再利用の実害はここでは無視できる
# （実測の誤検出はいずれも 327〜617時間前の pidfile 由来で、2時間窓には1件も無かった）。
LISTEN_LEGACY = float(os.environ.get("OFFICE_LISTEN_LEGACY", 2 * 3600))


_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


MINIONS_LIVE = 60.0   # minionsLive: 直近この秒数に書いたサブエージェントの jsonl だけ（終わった子は 60 秒で数えない）
ASK_GRACE = 3.0       # 掲示が出てすぐは❗にしない（下の理由）
# R86-H2: 掲示の生死は**心拍**（hook が毎 POLL に mtime だけ更新）で判定する。deadline は最後の砦。
# 人間が TUI で答えると Claude Code は hook をその場で kill し finally は走らない＝掲示が 12 時間残り、
# ❗の幽霊・デスクトップの回答が誰にも読まれない・スマホの指示が inbox に届かない、が同時に起きた（実測 3 件）。
ASK_STALE = float(os.environ.get("OFFICE_ASK_STALE", 10))   # POLL 1s × 10・スリープ復帰のジッタ込み
ASK_LITTER = 3600.0          # 心拍が止まって 1 時間＝死骸（prune で消す）
REPLY_LITTER = 600.0         # hook の FRESH(300s) の倍＝誰も受け取らない回答


_ASK_ID_RE = re.compile(r"[0-9a-f]{32}")


def _ask_postings(session):
    """R100-0: そのセッションの掲示ファイル [(askId|None, Path)]。
    新しい名前は <session>.<askId>.json（hook が 1 件ごとに作る）。旧名 <session>.json は移行窓
    （配備の瞬間にすでに待っていた旧 hook の掲示）だけ＝askId は None。"""
    out = [(None, APPROVALS / f"{session}.json")]
    pat = re.compile(re.escape(session) + r"\.([0-9a-f]{32})\.json")
    try:
        for f in APPROVALS.glob(f"{session}.*.json"):
            m = pat.fullmatch(f.name)
            if m:
                out.append((m.group(1), f))
    except OSError:
        pass
    return out


def _is_bot_session(session):
    """R126: 出勤の口の Bot（"bot-<id>"）。Bot の相談は承認の掲示板に置かない＝ここに掲示があっても読まない・書かない（不変条件 7）。"""
    return isinstance(session, str) and session.startswith(office_door.SESSION_PREFIX)


def pending_approvals(session, now=None, grace=0.0):
    """R100-0: いまそのセッションが人間へ聞いていること**全部**（古い順）。
    同じセッションで許可が 2 件並ぶことがある（並列のツール呼び出し・サブエージェント）。"""
    if not _SESSION_RE.match(session or "") or _is_bot_session(session):
        return []
    now = now or time.time()
    asks = [a for a in (_read_ask(session, ask_id, f, now, grace)
                        for ask_id, f in _ask_postings(session)) if a]
    asks.sort(key=lambda a: (a["ts"], a["askId"] or ""))
    return asks


def pending_approval(session, now=None, grace=0.0):
    """R86-H: いまそのセッションが**実際に**人間へ聞いていること（フックが publish した事実）。

    75秒ヒューリスティックは「止まっている＝聞かれているかもしれない」という推測にすぎず、
    ユーザーに『❗が出ているのに承認画面が無い』と言わせた原因だった。こちらは一次情報。
    掲示が無い/期限切れ/壊れている＝None（推測側の判定に委ねる＝旧セッションでも暗転しない）。
    R100-0: 複数並んでいるときは**最古の 1 件**＋`askCount`（答える側は必ず askId で 1 件を指す）。
    """
    asks = pending_approvals(session, now, grace)
    if not asks:
        return None
    return dict(asks[0], askCount=len(asks))


# R112-H: 掲示の questions の上限（hook と同じ値）。R126 から正本は office_common（出勤の口の相談も同じ値）
ASK_Q_MAX, ASK_Q_LEN, ASK_OPT_MAX, ASK_OPT_LEN = (office_common.ASK_Q_MAX, office_common.ASK_Q_LEN,
                                                  office_common.ASK_OPT_MAX, office_common.ASK_OPT_LEN)


def clean_ask_questions(v):
    """R112-H: 掲示の `questions`（AskUserQuestion の全部の問いと選択肢）を形で検証して写す。
    `[{q: str 1..200, options: [str 1..40] ≤4, multi: 0|1}] 1..8 件` だけ通す。1 件でも形が違えば None（何も足さない
    ＝問いの番号がずれた一部だけを見せない）。知らないキーは写さない。office_json の ask と中継の ask（relay_agent）が同じこれを通す。"""
    if not isinstance(v, list) or not 0 < len(v) <= ASK_Q_MAX:
        return None
    out = []
    for x in v:
        if not isinstance(x, dict):
            return None
        q, ops, multi = x.get("q"), x.get("options"), x.get("multi")
        if not (isinstance(q, str) and 0 < len(q) <= ASK_Q_LEN):
            return None
        if not (isinstance(ops, list) and len(ops) <= ASK_OPT_MAX
                and all(isinstance(o, str) and 0 < len(o) <= ASK_OPT_LEN for o in ops)):
            return None
        if type(multi) is not int or multi not in (0, 1):
            return None
        out.append({"q": q, "options": list(ops), "multi": multi})
    return out


def _read_ask(session, ask_id, path, now, grace):
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("session") != session:
        return None
    if (rec.get("askId") or None) != ask_id:
        return None                      # 名前と中身の askId が食い違う掲示は信じない
    if float(rec.get("deadline") or 0) < now:
        return None                      # フックが死んだ後の掲示は幽霊
    try:
        if now - path.stat().st_mtime > ASK_STALE:
            return None                  # 心拍が止まった＝hook が kill された幽霊（R86-H2）
            # 移行: 配備前から待機中の旧 hook（心拍なし）も 10 秒で幽霊扱い＝その質問はターミナルで答える。
            # 次の PermissionRequest からは新 hook（毎回スクリプトを読み直す）が心拍を打つ。互換経路は作らない。
    except OSError:
        return None
    # ★grace: PermissionRequest フックは「結局そのまま許可される操作」でも一度は発火する
    # （信頼済みフォルダへの Write 等・実機で確認）。掲示は出るがコンマ数秒で消える＝
    # ❗を一瞬光らせてスマホへ誤プッシュする。数秒生き残った掲示だけを「本当に止まっている」と見る。
    if grace and now - float(rec.get("ts") or 0) < grace:
        return None
    kind = "question" if rec.get("kind") == "question" else "permission"
    opts = [str(o) for o in rec.get("options") or [] if isinstance(o, str)][:4]
    # R102-11: hook が掲示に書いた問いの数・複数選択（整数だけ）。無い（旧 hook）なら transcript から推す
    shape = {k: rec[k] for k, hi in (("qn", 100), ("multi", 2))
             if kind == "question" and type(rec.get(k)) is int and 0 <= rec[k] < hi}
    # R112-H: AskUserQuestion の全部の問いと選択肢（形を検証して写す・違う形は何も足さない）。
    # 許可（Bash のコマンド全文）や計画の承認には付けない
    qs = clean_ask_questions(rec.get("questions")) if (kind == "question" and rec.get("tool") == "AskUserQuestion") else None
    if qs:
        shape["questions"] = qs
    # R142-S1-0: Mac の画面だけの段と札（下の _ask_level）。許可の掲示で段が読めたときだけ付ける
    level = _ask_level(rec) if kind == "permission" else None
    if level:
        shape["level"], shape["tags"] = level, _ask_tags(rec, level)
    return {"tool": short(rec.get("tool") or "", 40), "kind": kind,
            "title": short(rec.get("title") or "", 200), "options": opts, **shape,
            "ts": float(rec.get("ts") or now), "askId": ask_id,
            # R100-1b: hook の危険判定が「スマホから許可できる形」と言ったか（中継へは 0/1 だけ・中身は封書）。
            # R102-2: review（全文を読んで 2 段）も 1。段と警告は封書（kind:"ask"）の中だけ
            # R103-1: mac の段も全文が読めればスマホから（全文確認＋Face ID）
            "remote": 1 if (kind == "permission" and rec.get("level") in ("remote", "review", "mac")
                            and isinstance(rec.get("inputCanon"), str)) else 0}


# R142-S1-0: Mac の画面だけの段（ask.level）と札（ask.tags）。中継の表（relay_agent._ALLOW_ASK）には足さない
# ＝スマホへは今までどおり remote の 0/1 だけ（段・理由・警告は端末の鍵で封じた全文の中）。
# 段は掲示の level と全文の有無から 4 つに決める: remote・review（ON の間タップで通る形）／mac（種類で決まった危ない形
# ＝削除・送信・設定…）／unjudged（判定できなかった形＝読めない・大きすぎる・動的…・全文を置かない＝Mac だけ）。
# 掲示の level は mac と unjudged を分けない（hook は判定できない形も "mac" と書く）＝ここで approval_policy.phone_approvable
# （hook・daemon の 14 段・tools/approval_flow_stats.py と同じ 1 本）にかける。段の無い掲示（旧 hook）・質問・計画の承認には
# 付けない＝画面にとって「段が分からない」。札は画面に出す短い記号だけ: review＝掲示の警告のタグ（無ければ理由）／
# mac・unjudged＝掲示の理由（mac の掲示はタグを持たない）。approval_policy.REASONS・approval_review.TAGS の形の記号のみ・12 個まで。
_ASK_TAG_RE = re.compile(r"[a-z][a-z0-9-]{0,23}")
ASK_TAGS_MAX = 12


def _ask_symbols(v):
    """掲示の理由・タグの列から、画面に出してよい短い記号だけ（形が違う要素は落とす）。"""
    return [x for x in (v if isinstance(v, list) else []) if isinstance(x, str) and _ASK_TAG_RE.fullmatch(x)][:ASK_TAGS_MAX]


def _ask_level(rec):
    """許可の掲示 1 件の段（remote／review／mac／unjudged）。段が読めない掲示は None。"""
    lv = rec.get("level")
    if lv not in ("remote", "review", "mac"):
        return None
    if not isinstance(rec.get("inputCanon"), str):
        return "unjudged"                    # 全文が無い＝hook が判定できなかった形（Mac だけ）
    reasons = rec.get("reasons") if isinstance(rec.get("reasons"), list) else []    # 崩れた形は「理由なし」＝mac にしない
    return lv if approval_policy.phone_approvable(lv, reasons) else "unjudged"


def _ask_tags(rec, level):
    """段に添える札（画面に出す記号）。"""
    if level == "review":
        return _ask_symbols(rec.get("tags")) or _ask_symbols(rec.get("reasons"))
    if level in ("mac", "unjudged"):
        return _ask_symbols(rec.get("reasons"))
    return []


# R142-S1-0 ②: 掲示の出現（ask_seen）＝GET /api/office が掲示を最初に Mac の画面（明るい画面・メニューバー）へ返した時刻を、
# askId ごとに 1 回だけ計器へ（掲示から画面までの遅れの度数）。60 秒の見回り（_watch_once）と中継の配達員は書かない
# （遅れが 60 秒の粒度になる・画面に返していない）。この daemon が起きる前からあった掲示は遅れが分からない＝数えない（印だけ付ける）。
# 書くのは種類・段・在席（macActive）・遅れの度数の枠だけ（askId とセッションはメモリの中の重複よけだけ）。
# 本人裁定（2026-11-21・作りを小さく）: 最初に画面へ返した時に「済み」にして 1 回だけ書く＝書けなかったらその 1 件は欠ける
# （書き直しの状態を持ち回らない・14 日の度数なので 1 件の欠けは許す）。書けなかった回数はメモリで数えて ⚙ の診断に出す。
_ASK_SEEN = collections.OrderedDict()      # askId → True（返したことがある＝重複よけ・古い順に追い出す）
_ASK_SEEN_MAX = 4096
_ASK_SEEN_LOCK = threading.Lock()
_ASK_SEEN_MISS = [0]                       # 書けなかった回数（この起動の間）
_PROC_START = time.time()


def _funnel_ask_seen(data, now=None):
    """office_json（Mac の画面へ返した物）の中の掲示のうち、初めて返した物を ask_seen として 1 行ずつ書く。計器は本流を止めない。"""
    try:
        now = time.time() if now is None else now
        mac = data.get("macActive") if isinstance(data, dict) else None
        for e in (data.get("employees") if isinstance(data, dict) else None) or []:
            a = e.get("ask") if isinstance(e, dict) and e.get("vendor") != "bot" else None
            aid = a.get("askId") if isinstance(a, dict) else None
            if not (isinstance(aid, str) and _ASK_ID_RE.fullmatch(aid)):
                continue
            with _ASK_SEEN_LOCK:
                if aid in _ASK_SEEN:
                    continue
                _ASK_SEEN[aid] = True                                  # 書く前に「済み」＝並行の GET も 2 回目の GET も書かない
                while len(_ASK_SEEN) > _ASK_SEEN_MAX:
                    _ASK_SEEN.popitem(last=False)
            ts = a.get("ts")
            if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts < _PROC_START or ts > now + 5:
                continue                                               # 遅れが分からない掲示＝数えない
            fields = {"kind": a.get("kind"), "bin": office_funnel.bin_of(max(0.0, now - ts))}
            if a.get("level") in office_funnel.FIELDS["level"]:
                fields["level"] = a["level"]
            if type(mac) is int and mac in (0, 1):
                fields["mac"] = mac
            if office_funnel.record("ask_seen", now, **fields) and not office_funnel.append(_HOME, "ask_seen", now=now, **fields):
                with _ASK_SEEN_LOCK:
                    _ASK_SEEN_MISS[0] += 1
    except Exception:                          # noqa: BLE001 - 計器の失敗で画面への返事を壊さない
        pass


def _ask_raw(session, ask_id, now=None):
    """R100-1b: 生きている掲示 1 件の中身（inputCanon を含む・0600 のローカルファイル）。許可の検査と封書だけが読む。
    生死の判定は _read_ask と同じ（deadline・心拍）＝ hook が kill された掲示に許可を書かない。"""
    if (not _SESSION_RE.match(session or "") or _is_bot_session(session)
            or not (isinstance(ask_id, str) and _ASK_ID_RE.fullmatch(ask_id))):
        return None
    now = now or time.time()
    path = APPROVALS / f"{session}.{ask_id}.json"
    if not _read_ask(session, ask_id, path, now, 0.0):
        return None
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("askId") == ask_id else None


def write_approval_reply(session, behavior, message="", *, src, ask_id, extra=None):
    """フックが待っている回答を置く。allow を通せるのは src="local"（Macの前の人間）だけ
    ＝この関数がどこから呼ばれても、中継経由が実行許可に化けない（最終判定はフック側）。
    R100-0: `src` と `ask_id` はキーワード専用・既定値なし（呼び出し側が必ず「誰が・どの 1 件に」を言う）。
    ask_id=None は旧名 <session>.reply.json（移行窓の旧 hook 宛）＝remote からは書かない。
    R126: Bot（"bot-<id>"）は拒む＝Bot の相談は掲示板に置かない・Bot への答えは言葉だけ（出勤の口の inbox）＝allow を渡す道が無い。"""
    if not _SESSION_RE.match(session or ""):
        raise ValueError("bad session")
    if _is_bot_session(session):
        raise ValueError("bot sessions have no approvals (answers go through office_door)")
    if ask_id is None:
        if src == "remote":
            raise ValueError("remote reply needs askId")
        name = f"{session}.reply.json"
    elif isinstance(ask_id, str) and _ASK_ID_RE.fullmatch(ask_id):
        name = f"{session}.{ask_id}.reply.json"
    else:
        raise ValueError("bad askId")
    APPROVALS.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(APPROVALS, 0o700)
    except OSError:
        pass
    rec = {"session": session, "behavior": "allow" if behavior == "allow" else "deny",
           "message": short(message or "", 2000), "src": src, "ts": time.time()}
    if ask_id:
        rec["askId"] = ask_id
    # R100-1b: remote の回答に添える照合値（hook が自分の入力から作り直した値と比べる）。決まったキーだけ。
    # R114: mode（"tap"＝ON の間のタップ・Face ID 無し）＝hook は自分の再計算が remote／review でなければ拒否する
    for k in ("inputSha", "device", "reqId", "mode"):
        v = (extra or {}).get(k)
        if isinstance(v, str) and len(v) <= 64:
            rec[k] = v
    # R142-S1-0 ②: Mac の画面の入口の記号（数字キー・クリック・2 回押しの 1 回目）。表示と計数のためで認証ではない。
    # 許可表（office_funnel.APPROVAL_VIA）の記号だけ・Mac の前の答え（local）だけ＝hook が decide の監査の行へ写す
    via = (extra or {}).get("via")
    if src == "local" and isinstance(via, str) and via in office_funnel.APPROVAL_VIA:
        rec["via"] = via
    tmp = APPROVALS / f".{name}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, APPROVALS / name)
    return rec


def session_listening(session, now=None):
    """そのセッションが**いま指示を受け取れるか**。判定不能は False（フェイルセーフ＝
    「届く」と嘘をつかない）。False でも投函は無駄にならない: inbox に残り、そのセッションが
    次にターンを終えた瞬間に配達される（TTL内なら）。＝送信をブロックする理由にはならない。"""
    p = INBOX / f".{session}.pid"
    try:
        st = p.stat()
    except OSError:
        return False
    age = (now or time.time()) - st.st_mtime
    if age <= LISTEN_STALE:
        return True                 # 心拍（新hook）＝今この瞬間ループが回っている直接の証拠
    if age > LISTEN_LEGACY:
        return False
    try:                            # 移行期のみ: 旧hookは心拍を打たないので pid 生存で補う
        pid = int(p.read_text(encoding="utf-8").strip().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)             # シグナル0＝存在確認のみ（何も送らない）
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _session_transcript(session):
    """sessionId → 実transcriptパス（PROJECTS配下の glob のみ＝閉じ込め）。無ければ None。
    呼び出し側が _SESSION_ID_RE を通してから呼ぶ（形式不正は400・不在は200+空）。"""
    try:
        for p in PROJECTS.glob(f"*/{session}.jsonl"):
            return p
    except OSError:
        pass
    return None


# R102-4: 合成のエラー行の種類（本文は持たない・enum だけ）。利用上限＝時間をおくかモデルを替える／会話の長さ＝/compact か
# 新しいセッション／それ以外の API エラー（過負荷・レート・通信）＝「続けて」で再開できることが多い
_ERR_LIMIT_RE = re.compile(r"reached your .{0,40}limit|usage limit|limit reached|out of (?:extra )?usage|"
                           r"credit balance|usage credits", re.I)
_ERR_CTX_RE = re.compile(r"prompt is too long|context (?:window|length)|too many tokens|input length", re.I)
PERM_MODES = frozenset({"default", "acceptEdits", "plan", "bypassPermissions", "dontAsk", "auto"})
_ERR_VERB = {
    "limit": lambda: L("利用上限で停止", "stopped at the usage limit"),
    "ctx": lambda: L("会話の長さの上限で停止", "stopped: conversation too long"),
    "api": lambda: L("API エラーで停止", "stopped by an API error"),
}


def _api_error_kind(text):
    if _ERR_LIMIT_RE.search(text or ""):
        return "limit"
    if _ERR_CTX_RE.search(text or ""):
        return "ctx"
    return "api"


_INVALID_UTF8_BYTES = re.compile(r"[\udc80-\udcff]+")


def _state_phrase(state, kind, verb, target):
    """state から作る定型の言葉（parse_session と走査の合わせ直しの 1 か所）→ (verb, target)。
    resting＝「休憩中」（target は空）・waiting で kind が said＝「指示待ち」（target はそのまま）・ほかは verb と target のまま
    （道具の名前・本文に由来する言葉は state で作らない）。言葉は L（走査の言語）で引く。"""
    if state == "resting":
        return L("休憩中", "on break"), ""
    if state == "waiting" and kind == "said":
        return L("指示待ち", "awaiting orders"), target
    return verb, target


def parse_session(path, now, estimate=None):
    """1セッションのjsonl末尾から社員カード情報を作る。

    R144-M3-S1b（差し戻し 1）: estimate に辞書を渡すと、transcript だけから推定した state（掲示〔ask〕の上書きの前）・
    state の定型の言葉を置く前の verb と target・定型を置いたか（止まった理由と中断の行は置かない）を入れる
    （返す社員の行は渡さないときと 1 文字も変わらない）。走査は言葉を最後の state に合わせ直すのに、identity_gate の
    --mismatch は transcript 由来の state に使う。"""
    mtime = path.stat().st_mtime
    age = now - mtime
    lines = tail_lines(path, preserve_invalid=True)
    task_lines = _task_lines(path, session_key=str(path), now=now)
    if not lines:
        return None

    cwd = branch = ""
    status_verb, status_target = L("待機中", "standing by"), ""
    kind = "idle"
    last_tool_name = ""
    recent_feed = []

    parsed = []
    skill_events = []
    custom_title = None            # R85-1: 窓に custom-title 行が無ければ None（記憶を使う）
    ai_title = None                # R123-A: 窓に ai-title 行が無ければ None（記憶を使う）
    perm_mode = None               # R86-F: 窓に permission-mode 行が無ければ None＝不明
    settings = {}
    for ln in lines:
        # surrogateescape が残した不正バイトだけを落とし、状態推定には従来と同じ文字列を渡す。
        ln, invalid_bytes = _INVALID_UTF8_BYTES.subn("", ln)
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if d.get("cwd"):
            cwd = d["cwd"]
        if d.get("gitBranch"):
            branch = d["gitBranch"]
        t = d.get("type")
        if not invalid_bytes and (t == "assistant" or "effort" in d):
            message = d.get("message")
            model = message.get("model") if t == "assistant" and isinstance(message, dict) else None
            # API エラー等の合成行はモデル ID を持たない。
            settings.update(office_common.model_settings(None if model == "<synthetic>" else model,
                                                         d.get("effort")))
        if t == "permission-mode":
            # R86-F: 現在の権限モード（last-wins）。❗の誤検知を止める唯一の一次情報。
            pm = d.get("permissionMode")
            if isinstance(pm, str) and pm:
                perm_mode = pm
        if t == "custom-title":
            # /rename のカスタム名。ループで自然に last-wins（＝最後の1件が現在値）。
            # 兄弟の ai-title（自動生成・更新され続ける）と agent-name（自動命名と混在）は
            # 採用しない（docs/transcript-format.md）。非文字列は無視。
            ct = d.get("customTitle")
            if isinstance(ct, str):
                custom_title = short(ct, 30)
        if t == "ai-title":
            # R123-A: 自動タイトルは title に混ぜず aiTitle へ（表示側が title → aiTitle → プロジェクト名の順で使う）
            at = d.get("aiTitle")
            if isinstance(at, str):
                ai_title = short(" ".join(at.split()), 40)
        if t in ("user", "assistant"):
            skill_events.append(d)
            parsed.append(d)
            if len(parsed) > 120:
                parsed.pop(0)

    if not parsed:
        return None

    title = _remembered_title(str(path), custom_title, now, mtime)
    ai_title = _remembered_title(str(path), ai_title, now, mtime, memory=_AI_TITLE_MEMORY)
    perm_mode = _remembered_perm_mode(str(path), perm_mode, now, mtime)
    skills = remembered_skills(str(path), skill_events, now, mtime)
    tasks = _remembered_tasks(str(path), task_lines, now, mtime)
    work = _work_from_tasks(tasks)

    # R86-D: 鮮度は**中身の最終イベント時刻**で測る。Claude Code はアイドルな transcript も
    # 1時間ごとに touch する（実測: サイズがバイト単位で同一のまま mtime だけ +3600秒）ため、
    # mtime を鮮度にすると **90時間前に終わったセッションが「出勤中」に居座る**（実測で
    # 表示13人中7人=53%が幽霊）。ユーザーはその幽霊をタップして「指示が届かない」と感じる。
    # timestamp を持たない行しか無い場合（合成フィクスチャ等）は従来どおり mtime へフォールバック。
    last_event = max((transcript_event_time(d, 0.0) for d in parsed), default=0.0)
    if last_event > 0:
        age = max(0.0, now - last_event)

    def blocks(d):
        c = (d.get("message") or {}).get("content")
        return c if isinstance(c, list) else []

    latest_pending_question = _latest_pending_question(parsed, blocks)
    last_tool_block = None
    for d in reversed(parsed):
        bs = blocks(d)
        if d["type"] == "assistant":
            tools = [b for b in bs if isinstance(b, dict) and b.get("type") == "tool_use"]
            if tools:
                last_tool_name = tools[-1].get("name", "")
                last_tool_block = tools[-1]
                status_verb, status_target = describe_tool(
                    last_tool_name, tools[-1].get("input"))
                kind = "tool"
                # AskUserQuestion が未回答のまま止まっている → 質問文を拾う
                if last_tool_name == "AskUserQuestion":
                    status_target = _question_text(tools[-1], status_target)
                break
            texts = [b for b in bs if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()]
            if texts:
                status_verb, status_target = L("報告中", "reporting"), short(texts[-1]["text"], 42)
                kind = "said"
                break
            if any(isinstance(b, dict) and b.get("type") == "thinking" for b in bs):
                status_verb, status_target, kind = L("考え中…", "thinking…"), "", "think"
                break
        else:
            if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in bs):
                status_verb, status_target, kind = (L("考え中…", "thinking…"),
                                                    L("結果を確認して次の一手", "reviewing results"),
                                                    "think")
                break
            content = (d.get("message") or {}).get("content")
            if isinstance(content, str) and content.strip():
                status_verb, status_target = L("指示を受領", "got instructions"), short(content, 42)
                kind = "order"
                break

    # R102-4: 最後の行で「止まった理由」を読む（本人「作業中なのに指示待ち」「止まっているのに分からない」）。
    #   合成のエラー（isApiErrorMessage＝API エラー・利用上限・会話の長さの上限）→ err（種類の enum だけ・本文は持たない）
    #   中断（Esc＝「[Request interrupted by user…」・Stop フックは走らない）→ interruptedAt（ターンの追跡がこれより前なら閉じたもの）
    err = None
    interrupted_at = 0.0
    last = parsed[-1]
    if last.get("type") == "assistant" and last.get("isApiErrorMessage") is True:
        etext = " ".join(str(b.get("text") or "") for b in blocks(last)
                         if isinstance(b, dict) and b.get("type") == "text")
        err = {"k": _api_error_kind(etext), "ago": int(age)}
        status_verb, status_target, kind = _ERR_VERB[err["k"]](), "", "idle"
    elif last.get("type") == "user":
        c = (last.get("message") or {}).get("content")
        texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in (c if isinstance(c, list) else [])
                                               if isinstance(b, dict) and b.get("type") == "text"]
        if any(t.startswith("[Request interrupted by user") for t in texts):
            interrupted_at = transcript_event_time(last, 0.0) or mtime
            status_verb, status_target, kind = L("中断しました", "interrupted"), "", "idle"

    if err or interrupted_at:
        state = "waiting" if age < 1800 else "resting"
    elif age < 25:
        state = "working"
    elif age < 240 and kind in ("tool", "think", "order"):
        state = "working"
    elif age < 1800:
        state = "waiting"
    else:
        state = "resting"
    # R144-M3-S1b（差し戻し 1）: state から作る定型の言葉は _state_phrase の 1 か所（止まった理由・中断の行は置かない）。
    # 走査は重ねの後の最後の state に合わせ直す（_align_state_phrase）＝定型を置く前の言葉を estimate に残す
    phrased = not (err or interrupted_at)
    if isinstance(estimate, dict):
        estimate.update(state=state, verb=status_verb, target=status_target, phrased=phrased)
    if phrased:
        status_verb, status_target = _state_phrase(state, kind, status_verb, status_target)

    # 10行=スマホ承認判断に足る文脈量（3行では中継の💬除去後1-2行しか残らずユーザーFBで拡大・2026-07-13）
    for d in reversed(parsed):
        if len(recent_feed) >= 10:
            break
        for b in reversed(blocks(d)):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                v, t = describe_tool(b.get("name", ""), b.get("input"))
                recent_feed.append(f"{v} {t}".strip())
            elif b.get("type") == "text" and b.get("text", "").strip():
                recent_feed.append("💬 " + short(b["text"], 100))
            if len(recent_feed) >= 10:
                break

    # 会話ウィンドウ用: 直近の報告(assistantテキスト)と受けている指示(userテキスト)
    last_said = last_order = ""
    for d in reversed(parsed):
        if not last_said and d["type"] == "assistant":
            for b in reversed(blocks(d)):
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip():
                    last_said = short(b["text"], 1000)
                    break
        if not last_order and d["type"] == "user":
            c = (d.get("message") or {}).get("content")
            if isinstance(c, str) and c.strip() and not c.lstrip().startswith("<"):
                last_order = short(c, 600)
        if last_said and last_order:
            break

    # 承認待ち検知: 最後のイベントがツール実行のまま75秒以上止まっている
    # （権限ダイアログ待ち or 長時間コマンドの可能性）
    approval_min = 0
    question = ""
    question_options = None
    if kind == "tool" and age > 75:
        if last_tool_name == "AskUserQuestion" and latest_pending_question is last_tool_block:
            # 未回答の質問はresting帯でも残す（ユーザーの回答待ちは時間で消さない）。
            # status_targetはresting遷移で空になるため、質問文はツールブロックから直接導出する。
            question = _question_text(latest_pending_question, status_target)
            try:
                q = latest_pending_question["input"]["questions"][0]
                question_options = _question_options(q)
            except (KeyError, IndexError, TypeError):
                pass
        elif age < 1800 and can_prompt(perm_mode, last_tool_name,
                                       (last_tool_block or {}).get("input")):
            # resting帯(30分超)のtool止まりはクラッシュ/放置残骸＝❗を出し続けない（誤プッシュ通知の門番）
            # R86-F: さらに「そのツールが人間に聞き得るか」で門を絞る。bypassPermissions下で
            # ask ルールに該当しない Bash は聞かれない＝走っているだけなので❗にしない。
            approval_min = max(1, int(age // 60))

    # R86-H: PermissionRequest フックが publish した事実は、上の推測より常に強い。
    # フックが動いていれば「聞かれた瞬間」に❗が立つ（75秒待たない）し、
    # 人間がターミナルで答えた瞬間に掲示が消える（❗が居座らない）。
    ask = pending_approval(path.stem, now, grace=ASK_GRACE)
    if ask:
        # 人間の返事を待って止まっている＝「休憩中」でも「作業中」でもなく **あなた待ち**。
        # （resting のままだとラウンジへ歩いて行き、❗の相手が休んでいるように見える）
        state = "waiting"
        if ask["kind"] == "question":
            # R100-0（Codex レビュー）: 答える先は最古の掲示（ask.askId）＝表示する質問も同じ 1 件に揃える。
            # transcript の質問（最新）が掲示と別物なら、掲示の質問文と選択肢を出す（見えている質問と違う要求へ答えさせない）。
            norm = lambda x: " ".join(nfc(str(x or "")).split())    # noqa: E731
            if question and ask["title"] and not norm(question).startswith(norm(ask["title"])[:40]):
                question, question_options = ask["title"], None
            question = question or ask["title"]
            if not question_options and ask["options"]:
                # ★形を必ず [{label, desc}] に揃える（掲示は素の文字列で持つ）。
                # 素の文字列のまま載せると **スマホの選択肢ボタンが1つも描かれない**
                # （PWAの questionOptionEntries が option.label を読む）＝R86-H で実際に踏んだ。
                question_options = [{"label": o, "desc": ""} for o in ask["options"]]
        elif not approval_min:
            approval_min = max(1, int((now - ask["ts"]) // 60))
        # 掲示されてからの分（質問・プランでは approvalMin が立たない＝スマホが「いま」「0分」と出していた）
        ask["min"] = max(0, int((now - ask["ts"]) // 60))
        if ask["kind"] == "question" and ask["tool"] == "AskUserQuestion" and "qn" not in ask:
            shape = _question_shape(_pending_questions(parsed, blocks), ask["title"])
            if shape:
                ask["qn"], ask["multi"] = shape        # 2 問以上・複数選択は 1 タップで答えさせない（スマホ）

    minions = 0
    minions_live = 0
    # 子 transcript の発見規則は office_term.subagent_files が正本（R113-B: スマホの kids と同じ規則）
    for fp in office_term.subagent_files(path):
        try:
            since = now - os.path.getmtime(fp)
            if since < 900:
                minions += 1
            if since < MINIONS_LIVE:
                minions_live += 1
        except OSError:
            pass

    employee = {
        "session": path.stem,
        "vendor": "claude",
        **settings,
        "cwd": cwd,
        "branch": branch,
        # R85-1: /rename のセッション名（無ければ""）。表示側が title || disp で名前を合成する。
        # disp・採番（N号）は無改変＝既存ピンを壊さない（設計= R85計画）。
        "title": title,
        # R123-A: Claude Code の自動タイトル（無ければ""）。Mac の画面だけ＝中継には載せない（relay_agent._LOCAL_ONLY_ENTRY）
        "aiTitle": ai_title,
        "age": int(age),
        "mtime": mtime,
        "state": state,
        # R50: 直近イベントの種別。UIが「会議室へ行く/考え込む」を決める材料。
        # テキストではなく分類なので中継へ流しても本文は漏れない。
        "kind": kind,
        "verb": status_verb,
        # R110: 最後に呼んだ工具の名前（Bash/Edit/Read/Grep/WebFetch/TodoWrite …）。本文ではなく分類＝部屋の
        # 「用事」（本棚へ・掲示板へ・机で打鍵）の根拠。言語に依らない（verb は表示用の訳語）。中継の allowlist には足さない。
        "tool": short(last_tool_name, 40),
        "target": status_target,
        "feed": recent_feed,
        "skills": skills,
        "minions": minions,
        # 直近 60 秒に書いた子だけ（minions は終わった子も 15 分数える＝「作業中」の根拠にはこちらを使う）
        "minionsLive": minions_live,
        "pending": (INBOX / f"{path.stem}.json").exists(),
        # R86-D: 指示を今すぐ受け取れるか（Stop hook の待機が生きているか）。
        # 出勤中(SHOW_WINDOW=3h)と受信待機(hookの寿命)は別の窓なので、UIで正直に分ける。
        "listening": session_listening(path.stem, now),
        "lastSaid": last_said,
        "lastOrder": last_order,
        "question": question,
        "approvalMin": approval_min,
        "stuckTool": f"{status_verb} {status_target}".strip() if approval_min else "",
    }
    if ask:
        # R86-H: 「推測」ではなく「いま聞かれている事実」。UIはこれがある時だけ
        # 承認/回答ボタンを出す（フックが待っていないのに押せると嘘になる）。
        employee["ask"] = ask
    if err:
        employee["err"] = err
    if interrupted_at:
        employee["interruptedAt"] = interrupted_at          # ローカルだけ（中継の allowlist に無い）＝ターンの追跡が読む
    if perm_mode in PERM_MODES:
        employee["permMode"] = perm_mode                    # R102-4: 端末の見出し（plan・自動で編集・確認なし）
    if question_options:
        employee["questionOptions"] = question_options
    if work is not None:
        employee["work"] = work
    return employee



# ── R50 新UI: ui/ 配下の静的配信 ──────────────────────────────────
# 旧UIは単一HTMLで完結していたが、2スタイル構成では ESM・CSS・フォント・three.js を配る必要がある。
# ESモジュールは file:// から import できない（CORS）ので、この経路が無いと新UIは動かない。
# ui/ は開発者が置いたコードだけ＝ユーザーデータではないので、常に ROOT 側を配る（OFFICE_DATA を見ない）。
UI_DIR = ROOT / "ui"
_UI_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}


def ui_asset(rel):
    """/ui/<rel> を ui/ 配下へ閉じ込めて解決する。範囲外・未知拡張子・不存在は None。"""
    try:
        rel = unquote(rel)
    except (UnicodeError, ValueError):
        return None
    if "\x00" in rel:
        return None
    try:
        base = UI_DIR.resolve(strict=True)
        target = (UI_DIR / rel.lstrip("/")).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        target.relative_to(base)          # ../ で ui/ の外へ出る要求を拒否
    except ValueError:
        return None
    if not target.is_file() or target.suffix not in _UI_MIME:
        return None
    return target


def project_config_key(cwd, config, dirname=""):
    """project_label と同じ部分一致規則で既存の設定キーを返す。
    R144-M3-S1b（差し戻し 2）: 手で崩れた設定（projects が辞書でない・鍵が文字列でない）でも落ちない（当たらない＝None）。"""
    key_src = nfc(cwd) or nfc(dirname)
    projects = config.get("projects", {})
    if not isinstance(projects, dict):
        return None
    for pat in projects:
        if isinstance(pat, str) and nfc(pat) in key_src:
            return pat
    return None


def project_label(cwd, dirname, config, home_cwd=""):
    pat = project_config_key(cwd, config, dirname)
    if pat is None and home_cwd:
        pat = project_config_key(home_cwd, config)
    if pat is not None:
        meta = config["projects"][pat]
        if not isinstance(meta, dict):                # R144-M3-S1b（差し戻し 2）: 項目の形が崩れていても落ちない
            meta = {}
        return (meta.get("name") or Path(cwd).name, meta.get("role", ""))
    base = Path(cwd).name if cwd else dirname.strip("-").split("-")[-1]
    return nfc(base) or "未知のプロジェクト", ""


def load_history():
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def observed_peak(current):
    """同時に居たセッション数の最大値を更新して返す（増えたときだけ書く）。

    オフィスの広さはこの値で決まる（S≦8 / M≦12 / L≦18 / XL）。**増える方向にしか動かさない**:
    セッションを閉じるたびに机が消えると、動いている物が壊れたように見える。

    daemon と relay_agent は別プロセスで併走するので、読み→書きは flock で直列化する。
    直列化しないと 12 を書いた直後に 9 で上書きできる＝**部屋が縮む**（別モデルレビューが別プロセスで再現）。

    ここで `_lock`（スレッドロック）は**取らない**: この関数は `office_json()` が `_lock` を握ったまま
    呼ぶ経路にあり、`threading.Lock` は再入できないので自分で自分を待って**サーバーごと止まる**
    （実際に固まった）。flock は open ごとに効くのでスレッド間の直列化もこれで足りる。
    R115-S1 から走査は `_lock` の外（`_scan_lock` の中）で回る＝今は取っても固まらないが、要らないのは同じ。
    """
    try:
        cur = max(0, int(current))
    except (TypeError, ValueError):
        cur = 0

    def _read():
        try:
            data = json.loads(PEAK_FILE.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return 0
        if not isinstance(data, dict):      # null / [] / "x" でも壊れない（手編集・復元の事故）
            return 0
        try:
            return max(0, int(data.get("maxSeen") or 0))
        except (TypeError, ValueError):
            return 0

    if cur <= _read():                      # 大半はここで終わる（読みだけ＝安い）
        return _read()
    try:
        with _file_flock(PEAK_FILE):
            peak = _read()                  # ロックの中で読み直す（これが無いと lost update）
            if cur <= peak:
                return peak
            PEAK_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = PEAK_FILE.with_name(f".{PEAK_FILE.name}.tmp")
            tmp.write_text(json.dumps({"maxSeen": cur}), encoding="utf-8")
            tmp.replace(PEAK_FILE)
            return cur
    except OSError:
        return max(_read(), cur)            # 書けなくても、この周の値は返す（画面は縮まない）


def events_wired(event="Stop"):
    """R90-D5: イベント記録 hook（hooks/office-event.sh）が ~/.claude/settings.json に配線済みか。
    Stop に1つでも office-event.sh の entry があれば true（17 イベント全部の検査は install.sh の仕事）。
    hook_installed() と同じく設定以外は読まない・壊れていれば false。
    event: 別のイベントの配線を見る（PermissionRequest を拾えるか＝許可の保留が分かるか）。"""
    settings_file = _HOME / ".claude" / "settings.json"
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    groups = hooks.get(event) if isinstance(hooks, dict) else None
    if isinstance(groups, dict):
        groups = [groups]
    if not isinstance(groups, list):
        return False
    ours = 'bash "$HOME/.claude/hooks/office-event.sh"'      # hooks/install.sh の EV_CMD と同一文字列
    return any(isinstance(h, dict) and h.get("command") == ours
               and (not str(g.get("matcher") or "").strip() or g.get("matcher") == "*")   # installer の _unrestricted と同じ
               for g in groups if isinstance(g, dict)
               for h in (g.get("hooks") if isinstance(g.get("hooks"), list) else []))


def approval_wired():
    """R97-A: 許可プロンプトに答える hook（PermissionRequest・office-approval-wait.sh）が配線済みか。

    なぜ要るか: これまで office_json は Stop hook（配達）と 17 イベント（記録）しか見ておらず、
    UI の「📱 接続チェック」は承認 hook が未配線でも「✓ フックは配線済み」と言っていた。
    README は「権限プロンプトで止まった端末には PermissionRequest フックが答える」と書いているので、
    未配線の人は**書いてある機能が黙って効かない**状態に置かれる（2026-09-17 の棚卸し）。
    """
    settings_file = _HOME / ".claude" / "settings.json"
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    groups = hooks.get("PermissionRequest") if isinstance(hooks, dict) else None
    if isinstance(groups, dict):
        groups = [groups]
    if not isinstance(groups, list):
        return False
    return any(isinstance(h, dict) and "office-approval-wait" in str(h.get("command") or "")
               for g in groups if isinstance(g, dict)
               for h in (g.get("hooks") if isinstance(g.get("hooks"), list) else []))


def hook_installed():
    """~/.claude/settings.json の Stop hook 配線だけを確認する。

    Claude Code の hook 設定以外は判定にもレスポンスにも使わない。設定が
    無い、壊れている、または想定外の型なら未導入として扱う。
    """
    settings_file = _HOME / ".claude" / "settings.json"
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(settings, dict):
        return False
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    stop_hooks = hooks.get("Stop")
    if isinstance(stop_hooks, dict):
        stop_hooks = [stop_hooks]
    if not isinstance(stop_hooks, list):
        return False
    for group in stop_hooks:
        if not isinstance(group, dict):
            continue
        entries = group.get("hooks")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if (isinstance(entry, dict) and isinstance(entry.get("command"), str)
                    and "office-inbox-wait.sh" in entry["command"]):
                return True
    return False


# ── R50: セッション → プロジェクト集約（1アバター＝1プロジェクト） ──────────
# なぜ: 同じフォルダでターミナルを3本開くと「動画編集部 / 2号 / 3号」が別々の机に座る。
#       ユーザー評価＝「メタ認知の視点でシンプルさがなくなる」。1プロジェクト1人の同僚にする。
# 掟:  employees[] は**変えない**（旧UIの挙動と既存テストを守る＝併走の条件）。
#      集約結果は projects[] として並置し、新UIだけがこちらを読む。
_STATE_RANK = {"working": 0, "waiting": 1, "resting": 2}


def project_id_for(cwd, fallback=""):
    """席の永続化キー。cwd のハッシュなのでパスを含まず、中継へ載せても安全。"""
    src = nfc(cwd) or nfc(fallback)
    return hashlib.sha1(src.encode("utf-8")).hexdigest()[:12]


def present_growth(growth, roster, employees):
    """R123-C: growth.byProject を「いま居る人」の分だけにした**新しい** dict（growth_json の結果はキャッシュ＝書き換えない）。

    byProject は timeline に一度でも出たプロジェクト全部（session 単位の既定では 1 セッション 1 件）を持ち、
    使うほど際限なく太る（2026-11-09 実測 4,682 件・office_json 1.66 MB 中 1.59 MB・中継の荷物 231 KB 中 204 KB）。
    読み手（一覧のレベル・スマホのレベル・レベルアップの通知・3D の祝い）は全部いま居る人の id だけを引く。
    office（全体のレベル）・streak15 は全件から計算済みのまま。"""
    present = set()
    for row in [*(roster or []), *(employees or [])]:
        if isinstance(row, dict):
            present.update(v for v in (row.get("projectId"), row.get("session")) if isinstance(v, str) and v)
    by = growth.get("byProject") if isinstance(growth.get("byProject"), dict) else {}
    return {**growth, "byProject": {pid: row for pid, row in by.items() if pid in present}}


def _session_brief(e):
    """内訳表示用の最小情報。本文・パスは**構造的に持たない**（redactionに頼らない）。"""
    return {
        "session": e.get("session", ""),
        "vendor": e.get("vendor", "claude"),
        **office_common.model_settings(e.get("model"), e.get("effort")),
        "state": e.get("state", ""),
        "age": int(e.get("age") or 0),
        "attention": bool(e.get("approvalMin") or e.get("question")),
        "minions": int(e.get("minions") or 0),
        "pending": bool(e.get("pending")),
        # R96-B 残: 非代表セッションを開いたときの配達表示（📴/届く）が代表の値にならないように、
        # 受信待機と「承認フックが待っている」だけを運ぶ。ask は tool 名と kind だけ（本文は持たない）。
        **({"listening": e["listening"]} if isinstance(e.get("listening"), bool) else {}),
        **({"ask": {"tool": str(e["ask"].get("tool") or ""), "kind": str(e["ask"].get("kind") or "")}}
           if isinstance(e.get("ask"), dict) else {}),
    }


def group_by_project(employees, lang="ja", mode="project", estimates=None):
    """employees[] を roster[] へ畳む（employees は破壊しない）。

    mode="project"（関数既定＝既存テスト互換）: cwd 単位に集約＝1アバター=1プロジェクト。
    mode="session"（R86-A・scan_office の実既定）: 全セッションを単独グループへ＝
    1アバター=1セッション。session=自分なので投函・❗・Pushがそのセッションへ直接届く。
    代表セッション = ❗を出している中で最新 → 居なければ全体で最新（sessionモードでは自明に自分）。
    R144-M3-S1b（差し戻し 2）: 組の state は一番動いている人・言葉は代表から採る＝代表の state が組の state と違うと
    「作業中」と「指示待ち」が同じ席に並んだ（S1b の前から・avatarMode=project のとき）。estimates（session → parse_session の
    estimate・scan_office が渡す）があれば、代表の定型の言葉だけを組の state に合わせる（_align_state_phrase・代表と宛先は変えない）。
    """
    order = []
    groups = {}
    for e in employees:
        if e.get("external"):
            # 別Macの稼働体。まとめず1体1プロジェクトとして扱う（専用区画に置くため）。
            key = f"ext:{e.get('session', '')}"
        elif mode == "session" or e.get("vendor") == "bot":
            # R126: Bot（出勤の口）は avatarMode=project でも常に 1 体 1 組（cwd が空＝同じ名前で畳まれるのを防ぐ）
            # R86-A: 1アバター=1セッション（ext: と同じ流儀の単独グループ）
            key = f"ses:{e.get('session', '')}"
        else:
            key = f"cwd:{nfc(e.get('cwd') or '') or 'dept:' + nfc(e.get('dept') or '')}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(e)

    projects = []
    for key in order:
        members = groups[key]
        attn = [m for m in members if m.get("approvalMin") or m.get("question")]
        pool = attn or members
        lead = min(pool, key=lambda m: (int(m.get("age") or 0), m.get("session", "")))
        state = min((m.get("state", "resting") for m in members),
                    key=lambda s: _STATE_RANK.get(s, 9))
        words = lead
        if estimates and lead.get("state") != state:
            words = _align_state_phrase(dict(lead, state=state), estimates.get(lead.get("session"), {}), lead.get("state"))
        if lead.get("external"):
            pid = lead.get("session", "")
        elif key.startswith("ses:"):
            # R86-A: セッション単独アバターの派生ID= sha1(nfc(cwd+"\n"+session))[:12]。
            # `\n` はパスに出現しない＝cwdグループのIDと衝突不能。パス/セッションID平文を
            # 含まないので中継搬送可。席の永続化・PWAの回答済みフラグ・Push attnstate が独立キー化。
            pid = project_id_for(f"{lead.get('cwd', '')}\n{lead.get('session', '')}",
                                 lead.get("dept", ""))
        else:
            pid = project_id_for(lead.get("cwd", ""), lead.get("dept", ""))
        proj = {
            "projectId": pid,
            **({"arch": lead["arch"]} if "arch" in lead else {}),
            **({"color": lead["color"]} if "color" in lead else {}),
            "session": lead.get("session", ""),          # 代表＝指示の宛先
            "vendor": lead.get("vendor", "claude"),
            **office_common.model_settings(lead.get("model"), lead.get("effort")),
            "name": lead.get("dept", ""),
            "role": lead.get("role", ""),
            "cwd": lead.get("cwd", ""),
            # branch/lastOrder/skills/avatar は R85-2 で撤去（roster に表示先ゼロの
            # デッドペイロードだった。employees[] 側は MCP が読むため維持）
            "crew": len(members),
            "state": state,
            "kind": lead.get("kind", "idle"),
            "verb": words.get("verb", ""),
            "tool": lead.get("tool", ""),
            "target": words.get("target", ""),
            "age": min(int(m.get("age") or 0) for m in members),
            "minions": sum(int(m.get("minions") or 0) for m in members),
            "minionsLive": sum(int(m.get("minionsLive") or 0) for m in members),
            "pending": any(bool(m.get("pending")) for m in members),
            # R86-D: 1つでも受信待機していれば「届く」（sessionモードでは自分自身のみ）
            "listening": any(bool(m.get("listening")) for m in members),
            "attention": bool(attn),
            "approvalMin": int(lead.get("approvalMin") or 0),
            "question": lead.get("question", ""),
            "stuckTool": lead.get("stuckTool", ""),
            # R86-H: 代表が「いま聞かれている」なら、その事実ごと運ぶ（本文は中継前に落とす）
            "ask": lead.get("ask") or None,
            "lastSaid": lead.get("lastSaid", ""),
            "feed": lead.get("feed", []),
            "sessions": [_session_brief(m) for m in
                         sorted(members, key=lambda m: int(m.get("age") or 0))],
        }
        # R85-1: /rename のセッション名。lead は❗発生で入れ替わる（=lead依存だと
        # ポーリング毎に名前がチラつく）ので、title を持つメンバのうち sessionId 昇順で
        # 最初の1件を採用する（メンバ集合が変わらない限り不変の決定則）。
        titled = sorted((m for m in members if m.get("title")),
                        key=lambda m: m.get("session", ""))
        proj["title"] = titled[0]["title"] if titled else ""
        if "bg" in lead:
            proj["bg"] = {field: copy.deepcopy(lead["bg"][field]) for field in
                          ("id", "name", "state", "detail", "tempo", "inFlight", "fan")
                          if field in lead["bg"]}
            if lead["bg"].get("detail"):
                proj["detail"] = lead["bg"]["detail"]
        if lead.get("external"):
            proj["external"] = lead["external"]
        if lead.get("questionOptions"):
            proj["questionOptions"] = lead["questionOptions"]
        # R102-4: 止まった理由（API エラー・上限・会話の長さ）と権限モードは代表の値（enum だけ）
        if isinstance(lead.get("err"), dict):
            proj["err"] = dict(lead["err"])
        if lead.get("permMode") in PERM_MODES:
            proj["permMode"] = lead["permMode"]
        # R147 V2-a: 待ちの理由は代表の値。組の状態が代表の状態と違う時（ほかの人が働いている組）は付けない
        if isinstance(lead.get("wait"), dict) and lead.get("state") == state:
            proj["wait"] = dict(lead["wait"])
        # R69: work の counts はプロジェクト内の全セッションを合算する。
        # 代表(lead)だけを見ると、代表交代のたびにドーナツが急変して
        # 「タスクが完了した」ように見える（実測: 未着手8→2）。now/next/done の
        # リストは代表のものを維持（本文面は1セッション分で十分・宛先とも一致）。
        work_members = [m.get("work") for m in members if isinstance(m.get("work"), dict)]
        if work_members:
            counts = {"pending": 0, "in_progress": 0, "completed": 0}
            for w in work_members:
                c = w.get("counts") or {}
                for k in counts:
                    counts[k] += int(c.get(k) or 0)
            lead_work = lead.get("work") or {}
            proj["work"] = {
                "now": lead_work.get("now") or [],
                "next": lead_work.get("next") or [],
                "done": lead_work.get("done") or [],
                "counts": counts,
            }
        # 表示名: 同名プロジェクトが並ぶことは（cwd単位なので）原則ないが、
        # dept フォールバック時の衝突に備えて採番は残す。
        proj["disp"] = proj["name"]
        projects.append(proj)

    # R69: 採番はグループの不変キー（projectId=cwdハッシュ）昇順で振る。
    # 出現順（employeesの走査順=mtime依存）で振ると、ポーリング間で
    # 「制作本部(works)」↔「制作本部(works) 2号」が入れ替わる（実測）。
    seen = {}
    for p in sorted(projects, key=lambda p: p["projectId"]):
        n = seen.get(p["name"], 0) + 1
        seen[p["name"]] = n
        if n > 1:
            p["disp"] = f"{p['name']} #{n}" if lang == "en" else f"{p['name']} {n}号"
    return projects


def task_totals(projects):
    """参考画像1の TASKS パネル用。work{counts} の合算＝実データだけを出す（嘘の数値を出さない）。"""
    totals = {"pending": 0, "inProgress": 0, "completed": 0}
    for p in projects:
        counts = (p.get("work") or {}).get("counts") or {}
        totals["pending"] += int(counts.get("pending") or 0)
        totals["inProgress"] += int(counts.get("in_progress") or 0)
        totals["completed"] += int(counts.get("completed") or 0)
    return totals


_PRUNE_EVERY = 3600.0
_LAST_PRUNE = [0.0]
PID_LITTER = 24 * 3600          # 心拍は5秒毎・hookの寿命は12時間＝1日超の pidfile は必ず死骸
INBOX_TMP_LITTER = 600.0        # R142-S2a: 書き手の一時ファイル（rename まで数ミリ秒）＝10 分を超えて残るのは落ちた書き手の死骸


def _prune_inbox_stale(paths, now):
    """R142-S2a: 古い受信箱を消す。書き手と同じロックの中で古さを確かめ直してから（追記が入った新しいファイルを消さない）。
    ロックがすぐ取れなければ今回は消さない（次の 1 時間に回す＝走査を待たせない）。→ 消した数"""
    removed = 0
    try:
        with _inbox_try_lock() as got:
            if not got:
                return 0
            for f in paths:
                try:
                    if now - f.stat().st_mtime > INBOX_TTL * 2:
                        f.unlink(); removed += 1
                except OSError:
                    pass
    except OSError:
        pass                              # ロックのファイルが開けない＝今回は消さない
    return removed


def prune_inbox_litter(now=None):
    """指示ポストの置き場に溜まる死骸を掃除する（1時間に1回・失敗は黙って諦める）。

    実測（2026-08-28）: pidfile が **262個・最古35日前**、さらに宛先セッションが消えた
    51日前の未配達指示が1件残っていた。どちらも実害は無いが、放っておくと増え続ける。
    R86-H2（2026-09-15）: 承認の掲示板 office_approvals/ も対象（幽霊の掲示・未消費の回答が残っていた）。
    ★消してよい根拠: pidfile は hook が毎周 touch する（寿命12時間）ので1日以上古いものは
    死骸。指示は TTL=3時間で hook 自身が捨てるので、その倍を過ぎたものは誰も受け取らない。
    R142-S2a: 領収（.delivered/<id>）も同じ倍で消す（領収はその指示の投函より後に書かれる＝倍を過ぎた領収の指示は
    もう期限切れで配られない）。書き手の一時ファイル（`.` 始まりの `.tmp`）は 10 分。`_` 始まりとロックは消さない。
    """
    now = now or time.time()
    if now - _LAST_PRUNE[0] < _PRUNE_EVERY:
        return 0
    _LAST_PRUNE[0] = now
    if office_events is not None:
        office_events.prune(_HOME)
    office_waits.prune(_HOME, now)       # R147 V2-a: 死んだ待ちの札（心拍が 10 分より古い）
    removed = 0
    try:
        entries = list(INBOX.iterdir())
    except OSError:
        entries = []                     # inbox が無くても承認掲示板は掃除する（別モデルレビュー 2026-09-15）
    stale = []
    for f in entries:
        try:
            if f.name.startswith(".") and f.name.endswith(".pid"):
                if now - f.stat().st_mtime > PID_LITTER:
                    f.unlink(); removed += 1
            elif f.name.startswith(".") and f.name.endswith(".tmp"):
                if now - f.stat().st_mtime > INBOX_TMP_LITTER and f.is_file():
                    f.unlink(); removed += 1
            elif f.suffix == ".json" and not f.name.startswith("_"):
                age = now - f.stat().st_mtime
                if age > INBOX_TTL * 2:          # hook が捨てる窓の倍＝誰も受け取らない
                    stale.append(f)
        except OSError:
            pass
    if stale:
        removed += _prune_inbox_stale(stale, now)
    try:
        receipts = list((INBOX / INBOX_DELIVERED).iterdir())
    except OSError:
        receipts = []
    for f in receipts:
        try:
            if now - f.lstat().st_mtime > INBOX_TTL * 2 and not f.is_dir():
                f.unlink(); removed += 1
        except OSError:
            pass
    # R86-H2: 承認の掲示板も掃除する。掲示は心拍が止まって ASK_LITTER、回答/claim/tmp は REPLY_LITTER。
    # `_` 始まり（_e2e.log 等）は触らない。
    try:
        approvals = list(APPROVALS.iterdir())
    except OSError:
        approvals = []
    for f in approvals:
        try:
            if f.name.startswith("_"):
                continue
            age = now - f.stat().st_mtime
            if ".reply." in f.name or f.suffix == ".tmp":
                if age > REPLY_LITTER:
                    f.unlink(); removed += 1
            elif f.suffix == ".json":
                if age > ASK_LITTER:
                    f.unlink(); removed += 1
        except OSError:
            pass
    # R126: 出勤の口（期限の切れた相談を閉じて Bot の未読に expired を 1 件・14 日を過ぎた未読を捨てる）。
    # Bot が道具を呼ぶたびにも同じ掃除が走る＝ここは呼ばない Bot の分（数は removed に足さない＝ファイルを消した数ではない）
    try:
        office_door.sweep_all(_HOME, now)
    except Exception:
        pass
    return removed


# R144-M3-S1b: agents の待ちを state へ重ねる（source_claude_bg.overlay の agents の枝）の実行時スイッチ。
# office_config.json の agentsOverlay を走査のたびに読む（scan_office の頭の load_config）＝書き換えた次の走査で効く・
# 本体（daemon）と中継の配達員（relay_agent）の両方の走査に効く・再起動も plist の変更も要らない。
# 止めるのは真偽の false のときだけ（鍵が無い・真偽でない値は有効＝出荷時は有効）。止めると agents を空にする
# （agentsCli も偽＝S1b の前と同じ見え方）。一覧の照会そのものは続ける（観測の数〔S1a〕は agents_cli の照会に乗る）。
# 照会ごと止める環境変数 OFFICE_AGENTS_CLI=0 は plist の値＝常駐 2 本の入れ直しが要るので常用しない。
AGENTS_OVERLAY_KEY = "agentsOverlay"
# 直近の走査で overlay が agents の待ちで state を waiting に替えた数（診断の 1 行・数だけ・office_json に載せない）。
# 走査したプロセスのメモリにだけある（診断は daemon の走査の数）。走査の終わりに辞書ごと差し替える
_OVERLAY_LAST = [None]


def agents_overlay_enabled(config=None):
    """office_config.json の agentsOverlay が false のときだけ False（鍵が無い・真偽でない値・読めない設定は True）。"""
    try:
        cfg = config if isinstance(config, dict) else load_config()
    except OSError:
        return True
    return cfg.get(AGENTS_OVERLAY_KEY) is not False


def overlay_summary(now=None):
    """診断の「agents の待ちの重ね」の 1 行の材料（直近の走査の数と経過秒だけ）。まだ走査していなければ None。"""
    last = _OVERLAY_LAST[0]
    if not isinstance(last, dict):
        return None
    now = time.time() if now is None else now
    out = {key: last[key] for key in ("on", "cand", "changed", "kept")}
    out["ago"] = max(0, int(now - last["at"]))
    return out


# R144-M3-S1b（差し戻し 1・2）: 走査の道の設定。load_config の意味は変えない（書き込みの道〔読んで直して書く〕も使う＝読めない回に
# 既定を返すと、書き戻しで設定を消す）。走査はファイルを 1 回だけ読み（load_config の outcome）、その 1 回の結果で分ける:
# 無い＝既定・読めた＝その設定・読めない（権限・入出力の失敗・不完全な UTF-8・深すぎる入れ子）と壊れている（JSON として読めない・根が辞書で
# ない・走査が辞書として使う projects の形が崩れている）＝このプロセスで同じ道から直前に読めた設定（まだ無ければ既定）。
# 止め札 agentsOverlay も最後に読めた値のまま＝読めない回に勝手に有効へ戻さない。覚えるのは道と本文（返すときに読み直す＝深い入れ子でも
# 写しで落ちない・同じ設定の辞書を呼び手と共有しない）。本体と中継の配達員の両方の走査がここを通る
_SCAN_CONFIG = {"path": None, "text": None}


def _config_shape_ok(config):
    """走査が辞書として使う所の形を検める（決まりの正本＝office_common.config_shape_ok・projects_index も同じ物を使う）。崩れていれば False。"""
    return office_common.config_shape_ok(config)


def _last_scan_config(path):
    """このプロセスで同じ道から最後に読めた設定を、覚えた本文から作り直して返す（無い・道が違う・作り直せなければ既定）。"""
    if _SCAN_CONFIG["path"] == path and isinstance(_SCAN_CONFIG["text"], str):
        try:
            config = _finish_config(json.loads(_SCAN_CONFIG["text"]))
        except (ValueError, RecursionError):
            config = None
        if config is not None:
            return config
    return _default_config()


def _scan_config():
    """走査（scan_office）の道の設定。ファイルを 1 回だけ読み、読めない・壊れている回は直前に読めた設定（まだ無ければ既定）。例外を外へ出さない。"""
    path = str(config_file())
    outcome = {}
    try:
        config = load_config(outcome=outcome)
    except (OSError, ValueError, RecursionError):
        return _last_scan_config(path)
    if outcome.get("state") == "broken" or not isinstance(config, dict) or not _config_shape_ok(config):
        return _last_scan_config(path)
    try:
        text = json.dumps(config, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        text = None                                   # 本文にできない設定（試験の差し替えなど）は覚えない＝読めない回は既定
    _SCAN_CONFIG.update(path=path, text=text)
    return config


def _align_state_phrase(info, estimate, parsed_state):
    """R144-M3-S1b（差し戻し 1・2）: state から作った定型の言葉（_state_phrase）を、重ね（agents・bg・hook の記録）の後の最後の
    state に合わせる。掲示（ask）のある行・定型を置かなかった行（transcript の止まった理由・中断）・最後の行に止まった理由か中断が
    ある行（hook の記録の StopFailure だけが理由を運ぶ回を含む）・state が替わらなかった行はそのまま。
    道具の名前・本文に由来する言葉は estimate（parse_session が定型を置く前の verb と target）から戻す＝言葉を新しく作らない。"""
    state = info.get("state")
    if (info.get("ask") or not estimate.get("phrased") or state == parsed_state
            or isinstance(info.get("err"), dict) or info.get("interruptedAt")):
        return info
    verb, target = _state_phrase(state, info.get("kind"), estimate.get("verb", ""), estimate.get("target", ""))
    if verb == info.get("verb") and target == info.get("target"):
        return info
    return dict(info, verb=verb, target=target)


def _apply_waits(employees, now, agents=None):
    """R147 V2-a: 行に待ちの理由 `wait` を付ける（順番待ち・枠の回復待ち・指示待ち。形と優先の正本= office_waits.reason・docs/waits.md）。
    書くのはここ 1 か所（前の走査の値は残さない＝理由が消えたら鍵ごと消す）。順番待ちの札が 1 枚も無ければ ps は読まない。
    札から会話を引く pid は、`claude agents --json` の索引（agents）で確かめた物だけ（表示の行の pid は裏のジョブの控えから補った古い値のことがある）。
    分からなかった回（札は在るのにプロセスの一覧が読めない・途中の失敗）は、誰にも付けない。走査は落とさない。"""
    try:
        sessions = {e.get("session") for e in employees}
        pids = {a["pid"]: sid for sid, a in (agents or {}).items()
                if sid in sessions and isinstance(a, dict) and isinstance(a.get("pid"), int)}
        turns = office_waits.turn_waits(_HOME, now, pids)
        if turns is None:
            raise LookupError("turn waits unknown")
        for e in employees:
            wait = office_waits.reason(e, turns.get(e.get("session")))
            if wait:
                e["wait"] = wait
            else:
                e.pop("wait", None)
    except Exception:
        for e in employees:
            e.pop("wait", None)


def scan_office():
    now = time.time()
    prune_inbox_litter(now)
    # R102-4: 中継の配達員のプロセスでもイベントを読む（daemon ではスレッドが読むので何もしない）。OFFICE_EVENTS=0 は読まない
    #（main() がスレッドを起こさない条件と同じ＝無効化の設定を同期の読み取りで破らない・別モデルレビュー）
    refresh = getattr(office_events, "refresh", None) if office_events is not None else None
    if refresh is not None and os.environ.get("OFFICE_EVENTS") != "0":
        refresh(_HOME)
    # R144-M3-S1b（差し戻し 1）: 走査の道の設定（読めない・壊れている回は直前に読めた設定＝走査ごと落とさない・止め札も最後の値のまま）
    config = _scan_config()
    global _LANG
    _LANG = office_lang(config)
    bg = source_claude_bg.bg_index(_HOME, now, lang=_LANG)  # plan.md #23: detail は ja のときだけ通す
    # R144-M3-S1a: 一覧の読み手へ実体の道筋（_claude_bin＝裸の claude を PATH から起こさない）と最小の環境（_child_env＝鍵を渡さない）を渡す
    agents = (source_claude_bg.agents_cli(_HOME, now, **_agents_reader())
              if os.environ.get("OFFICE_AGENTS_CLI") != "0" else {})
    # R144-M3-S1b: 止めてある（agentsOverlay が false）なら agents を空に。照会は上で済ませる（観測の数を止めない）
    overlay_on = agents_overlay_enabled(config)
    if not overlay_on:
        agents = {}
    # cand＝ask が無く agents が待ちと言った行・changed＝そのうち overlay で state が waiting に替わった行・
    # kept＝changed のうち最後（hook の記録の重ねの後）まで waiting の行。画面に出す行だけ数える（門 G2 の e）
    overlay_stat = {"on": overlay_on, "cand": 0, "changed": 0, "kept": 0}
    sources = {
        "claude": {"fg": 0, "bg": 0, "agentsCli": bool(agents)},
        "codex": {"connected": False, "n": 0, "reason": "disabled"},
        "openclaw": {"connected": False},
        # R126: 出勤の口。ok＝台帳が読めた・bots＝登録数・n＝載せた行・asks＝開いている相談（数だけ・中継には載せない）
        "door": {"ok": True, "bots": 0, "n": 0, "asks": 0},
    }
    setup = {"hookInstalled": hook_installed(), "eventsWired": events_wired(),
             "approvalWired": approval_wired()}
    # 許可の保留が記録に出る配線か（出ない配線で「道具が走っている」と言い切ると本物の許可待ちを隠す）
    holds_seen = setup["eventsWired"] and events_wired("PermissionRequest")
    employees = []
    estimates = {}                     # R144-M3-S1b（差し戻し 2）: session → parse_session の estimate（組の言葉を組の state に合わせる材料・走査の中だけ）
    scan_dirs = PROJECTS.iterdir() if PROJECTS.is_dir() else ()
    for proj in scan_dirs:
        if not proj.is_dir():
            continue
        for f in proj.glob("*.jsonl"):
            try:
                if now - f.stat().st_mtime > SHOW_WINDOW:
                    continue
            except OSError:
                continue
            estimate = {}
            info = parse_session(f, now, estimate=estimate)
            waits = changed = False
            if info:
                job = bg.lookup(info["session"]) or bg.lookup(f.stem)
                agent = agents.get(info["session"])
                waits = bool(agent and agent.get("waiting")) and not info.get("ask")
                before = info.get("state")
                info = source_claude_bg.overlay(info, job, agent, now)
                changed = waits and before != "waiting" and info.get("state") == "waiting"
                # D6 接続口: overlay(info, home, now)。公式状態より強く、承認掲示より弱い。
                # 心拍だけが listening の正本なのでイベントでは上書きさせない。
                if office_events is not None and not info.get("ask"):
                    listening = info["listening"]
                    info = office_events.overlay(info, _HOME, now, asks_wired=setup["approvalWired"],
                                                 holds_seen=holds_seen)
                    if info.get("gone"): continue
                    info["listening"] = listening
                # R144-M3-S1b（差し戻し 1）: state から作った定型の言葉を、重ねの後の最後の state に合わせる（掲示のある行は変えない）
                info = _align_state_phrase(info, estimate, before)
            # R86-D: mtime のゲートを通っても、**中身**が SHOW_WINDOW より古ければ退勤扱い。
            # Claude Code がアイドルな transcript を1時間ごとに touch するため、mtime だけだと
            # 数十時間前に終わったセッションが居座り続ける（実測53%が幽霊）。
            # ★R86-H: ただし「いま人間の返事を待って止まっている」セッションは落とさない。
            # 止まっている＝新しいイベントが出ない＝古く見える、という構造なので、素直に
            # 窓で切ると**承認まちが3時間で画面から消える**（実測: 3時間45分ブロックされた
            # works セッションが❗224分と算出されたまま非表示だった）。掲示があれば生きている。
            if info and info.get("age", 0) > SHOW_WINDOW and not info.get("ask"):
                continue
            if info:
                dept, role = project_label(info["cwd"], proj.name, config,
                                           home_cwd=(job or {}).get("cwd", ""))
                info["dept"] = dept
                info["role"] = role
                employees.append(info)
                estimates[info["session"]] = estimate
                sources["claude"]["bg" if info.get("bg") else "fg"] += 1
                overlay_stat["cand"] += int(waits)
                overlay_stat["changed"] += int(changed)
                overlay_stat["kept"] += int(changed and info.get("state") == "waiting")
    _OVERLAY_LAST[0] = dict(overlay_stat, at=now)
    employees.sort(key=lambda e: e["mtime"], reverse=True)
    counts = {}
    for e in employees:
        n = counts.get(e["dept"], 0) + 1
        counts[e["dept"]] = n
        e["disp"] = (e["dept"] if n == 1
                     else f"{e['dept']} #{n}" if _LANG == "en"
                     else f"{e['dept']} {n}号")

    # R42.3: OpenClaw社員のマージ（disp採番後に追加＝oc名前空間で独立採番済み。
    # UIは employees[].external の休眠配線で点灯・PWAは机割当から除外済み）
    oc_emps, _oc_meta = openclaw_source.openclaw_employees(_HOME, now, lang=_LANG)
    employees.extend(oc_emps)
    sources["openclaw"]["connected"] = bool(_oc_meta.get("connected"))

    # R126: 出勤の口（登録した常駐 Bot・スクリプト＝session "bot-<id>"・vendor "bot"・external は付けない）。
    # 行は office_door が作る（本文とパスの鍵は空・feed も空・名前は bot- の中で採番済み）。口のファイルが壊れていても
    # オフィスは落とさない（例外は握る＝sources.door.ok が False）。R127: 中継には relay_agent の Bot 用の狭い allowlist で載る
    #（名前・役・状態・verb の縮約・問いと選択肢・ask の id8＝不変条件 8 の例外）。sources.door は中継に出さない
    try:
        door_emps, door_meta = office_door.door_employees(_HOME, now, lang=_LANG, show_window=SHOW_WINDOW)
        sources["door"] = {"ok": bool(door_meta.get("ok")), "bots": int(door_meta.get("bots") or 0),
                           "n": len(door_emps), "asks": int(door_meta.get("asks") or 0)}
    except Exception:
        door_emps = []
        sources["door"] = {"ok": False, "bots": 0, "n": 0, "asks": 0}
    employees.extend(door_emps)

    source_config = config.get("sources")
    if not isinstance(source_config, dict):
        source_config = {}
    if (source_config.get("codex", True)
            and os.environ.get("OFFICE_SOURCES_CODEX") != "0"):
        codex_emps, codex_meta = source_codex.codex_employees(_HOME, now, lang=_LANG)
        codex_counts = {}
        for e in codex_emps:
            n = codex_counts.get(e["dept"], 0) + 1
            codex_counts[e["dept"]] = n
            e["disp"] = (e["dept"] if n == 1
                         else f"{e['dept']} #{n}" if _LANG == "en"
                         else f"{e['dept']} {n}号")
        employees.extend(codex_emps)
        sources["codex"] = {"connected": bool(codex_meta.get("connected")),
                            "n": len(codex_emps), "reason": codex_meta.get("reason", "")}

    # 送信履歴（配達状況つき・新しい順12件）＋ R86-I「今日のオフィス」の実数
    # （画面に載せるのは件数だけ＝本文は乗らない。台帳は50件保持なので大量に送った日は
    #  頭打ちになりうる＝その旨は表示側で断らず、素直に「直近50件のうち今日ぶん」を出す）
    all_hist = load_history()
    day_start = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    today_sent = sum(1 for h in all_hist if float(h.get("ts") or 0) >= day_start)
    last_ts = max((float(h.get("ts") or 0) for h in all_hist), default=0.0)
    today_view = {"sent": today_sent,
                  "answered": _today_answered(),      # R96-B: 今日答えた❗（daemon 側の一次情報＝端末ごとに数字が違わない）
                  "lastSentAgo": int(now - last_ts) if last_ts else None,
                  "capped": len(all_hist) >= 50}
    # plan.md #13: disp が引けなかった古い行は `session[:8]`（生のIDの断片）を名前のように見せていた＝
    # 「プロジェクト名(works)」形式の他の行と体裁が違う古い別形式の行として混ざって見えた（実データで確認）。
    # まず現在のスキャンから名前を引き直し（セッションがまだ在籍していれば直る）、それも無ければ
    # 生のID断片を出さずに行ごと「最近の指示」の対象から外す（正規の名前を言えないなら無言）。
    hist = []
    for h in reversed(all_hist[-12:]):
        session = h.get("session", "")
        disp = h.get("disp") or next((e["disp"] for e in employees if e["session"] == session), "")
        if not disp:
            continue
        hist.append({
            "session": session,
            "disp": disp,
            "text": h.get("text", ""),
            "ts": h.get("ts", 0),
            "pending": (INBOX / f"{session}.json").exists(),
        })

    # R50: 新UIが読む集約ビュー。employees[] は旧UIのために無改造で残す。
    # キー名は roster（"projects" は projects_index のローカルパス一覧が持つ名前。
    # 「office_json に projects を混ぜない」既存の privacy 番人と衝突させない）。
    # R86-A: 粒度は avatarMode（既定 session=1アバター=1セッション・ユーザー裁定）。
    mode = avatar_mode(config)
    # Explicit accessory overrides also apply to Codex and background worktrees.
    for e in employees:
        pat = project_config_key(e.get("cwd", ""), config)
        if pat is None:
            pat = project_config_key((e.get("bg") or {}).get("cwd", ""), config)
        projects = config.get("projects")              # R144-M3-S1b（差し戻し 2）: 形の崩れた設定でも落ちない
        meta = projects.get(pat, {}) if isinstance(projects, dict) else {}
        if not isinstance(meta, dict):
            meta = {}
        if "arch" in meta and (meta["arch"] is None or
                               isinstance(meta["arch"], str) and meta["arch"] in PROJECT_ARCHES):
            e["arch"] = meta["arch"]
        if isinstance(meta.get("color"), str) and meta["color"] in PROJECT_COLORS:
            e["color"] = meta["color"]
    _apply_waits(employees, now, agents)
    roster = group_by_project(employees, _LANG, mode=mode, estimates=estimates)
    # R91: 個体（セッション）単位の見た目はフォルダ設定より強い。本人指摘
    # 「統一で全部変わるぐらいだったらそこまでいらない」＝1体ずつ変えられるのが要件。
    avatars = config.get("avatars")
    if isinstance(avatars, dict):
        for proj in roster:
            style = avatars.get(proj.get("projectId"))
            if not isinstance(style, dict):
                continue
            # 型を確かめてから集合に照合する（手編集で [] が入ると
            # unhashable の TypeError で /api/office ごと落ち、UIから直せなくなる）
            if "arch" in style and (style["arch"] is None
                                    or (isinstance(style["arch"], str)
                                        and style["arch"] in PROJECT_ARCHES)):
                proj["arch"] = style["arch"]
            # arch と同じく None は「既定へ戻す」＝フォルダ設定も解除する
            #（さもないと「既定」を押しても色が残り、押しても何も起きないUIになる）
            if "color" in style:
                if style["color"] is None:
                    proj.pop("color", None)
                elif isinstance(style["color"], str) and style["color"] in PROJECT_COLORS:
                    proj["color"] = style["color"]

    # R79-10 遠隔実行: 許可リスト（表示用の最小ビュー＝argv/cwd/envは載せない）と実行結果。
    # caps はUIの機能ゲート（旧Macでは▶実行ボタンを出さない＝版ズレ耐性）。
    recipes, _recipe_errors = office_actions.load_recipes()
    devices_now = load_devices()
    actions_view = {
        "recipes": office_actions.recipes_public(recipes),
        "results": office_actions.results_public(),
        # R87: 会話ビューアは「封じられる Mac」かつ「本人が ON にした」ときだけ出す。
        # 使えない環境では機能ごと消す＝平文で送るフォールバックは存在しない。
        "caps": {"actions": 1, "ws": 1,
                 "dialog": 1 if (dialog_seal.AVAILABLE and config.get("dialogRelay") is True) else 0,
                 # R100-1b: 封じられる ∧ ON の期限内 ∧ 有効な許可鍵が 1 本以上（relay_agent のプロセスで組む＝
                 # 未再起動の旧い relay_agent からは出ない＝版ズレは自動で「出さない」側）
                 "approve": office_approve.caps_approve(devices_now, dialog_seal.AVAILABLE)},
        # R100-1b: ON か・有効な許可鍵の照合コード（秘密ではない）。端末は自分の fp があるかで「登録済みか」を知る
        # R116-S1b: rk＝Mac で［延長］が押されて窓が開いている端末 id（スマホは自分の id があれば新しい秘密を求める）
        "approve": {**office_approve.approve_public(devices_now), "rk": rekey_pending(devices_now)},
    }
    # R80: 中継の今日の使用量（未設定/古い＝None＝UIは何も出さない）
    relay_view = relay_usage()
    event_seq = office_events.seq() if office_events is not None else 0
    last_events = office_events.recent(since_seq=event_seq - 1, limit=1) if event_seq else []

    # D8: local-only material for digest/XP; failures never affect office_json.
    # R126: Bot（出勤の口）の稼働は自己申告＝セッションの稼働分・XP に混ぜない（Bot の数え方は R132 で別に足す）
    try:
        timeline = sys.modules.get("office_timeline")
        if timeline is not None:
            project_ids = {member["session"]: project["projectId"]
                           for project in roster for member in project["sessions"]}
            timeline.record_states([dict(e, projectId=project_ids.get(e["session"],
                project_id_for(e.get("cwd", ""), e.get("dept", "")))) for e in employees
                if e.get("vendor") != "bot"], now)
    except Exception:
        pass

    # R98: 証拠列（台帳の「証拠」）。直近 24h の hook 記録から committed/tested/failed を付ける。
    # 中継の allowlist には載せない（既定で非搬送）。失敗しても office_json は落とさない。
    try:
        evidence = office_timeline.evidence_for(_HOME, [e.get("session", "") for e in employees], now)
        for e in employees:
            hit = evidence.get(e.get("session", ""))
            if hit:
                e["evidence"] = hit
    except Exception:
        pass

    try:
        growth = office_timeline.growth_json(_HOME, now)
    except Exception:
        growth = office_timeline.growth_from_events([])
    if isinstance(growth, dict):
        growth = present_growth(growth, roster, employees)
        growth["maxSeen"] = observed_peak(len(employees))

    return {
        # R90-D12: スキーマ版。docs/office-json.md が正本（v2 = sources/events/growth を持つ形）。
        "v": 2,
        # R97-D: 動いているコードの版。正本は server/office_version.py の 1 箇所だけ
        #（`"v"` はデータ形式の版で別物）。**中継の allowlist には足さない**＝新フィールドは
        # 既定でスマホに載せない、という不変条件をここでも守る（docs/office-json.md）。
        "app": {"version": office_version.VERSION},
        "officeName": config.get("officeName") or default_office_name(_LANG),
        "employees": employees,
        "sources": sources,
        "roster": roster,
        "history": hist,
        "today": today_view,
        "generatedAt": now,
        "setup": setup,
        "events": {"seq": event_seq, "wired": setup["eventsWired"],
                   "lastTs": last_events[0]["ts"] if last_events else 0},
        "growth": growth,
        "actions": actions_view,
        "relay": relay_view,
        "res": res_summary(now),
        # R82: 定型文は「遠隔から使うために自分で保存した再利用フレーズ」＝中継搬送が目的。
        # feed/history系のredaction対象にしない（上限8件×120字・label/textのみ）
        "templates": load_templates(),
        "launchable": launchable_projects(now),
        "lang": _LANG,
        "avatarMode": mode,          # R86-A: UIの文言分岐用（session/project・機微なし）
        # counts は MCP office_status の出勤サマリが読む（UI/PWAは world 側で再計算＝読まない）
        "counts": {
            "working": sum(1 for e in employees if e["state"] == "working"),
            "waiting": sum(1 for e in employees if e["state"] == "waiting"),
            "resting": sum(1 for e in employees if e["state"] == "resting"),
        },
        # rosterCounts は R85-2 で撤去（読者ゼロのデッドペイロードだった）
        "tasks": task_totals(roster),
        # R102-5: Mac の前に人がいる（1）・いない（0）。読めなければキーごと無し
        **({"macActive": ma} if (ma := mac_active(now)) is not None else {}),
    }


_cache = {"t": 0.0, "data": None}
_OPENCLAW_CACHE_SEC = 60.0
_openclaw_cache = {"at": None, "data": None}
_lock = threading.Lock()
# R115-S1: 走査（scan_office）は request thread のロックの外で回す。`_lock` は `_cache` と `_SCAN` の読み書きだけを守り、
# 走査の single flight（同時に 1 本だけ）は `_scan_lock` が持つ（順序は常に _scan_lock → _lock・逆は取らない）。
# _SWR（stale-while-revalidate）は main() が serve する間だけ True＝relay_agent・tests・--dump は従来どおり同期。
_SWR = False
# 古い値を返してよいのは、最後の走査が終わってから STALE_MAX 秒まで（UI・プローブの短い間隔をつなぐだけ）。それより後なら
# 呼び手が走査を待つ＝60 秒おきの見張り（_watch_loop の ❗ 通知）や間を空けた 1 回の読みが、古いままの値を掴まない。
STALE_MAX = 5.0
_scan_lock = threading.Lock()
# seq＝終わった走査の数（走査を待っていた呼び手が同じ 1 回の結果を受け取る印）・at＝最後の走査が終わった時刻・
# busy＝裏の走査が予約/実行中・thread＝その thread（テストが join する）・wseq＝ローカルの書き込みの数（_mark_written）・
# dseq＝今の値の走査を始めた時点の wseq（wseq と違えば、その値は書き込みの前＝古い値として返さない）・
# fails＝失敗した走査の数（poke の待ちと追いかけが「待つ間に失敗した＝起こし直さない」を見る印・差だけを見る）・
# slow＝SCAN_SLOW 秒を超えた走査の数
_SCAN = {"seq": 0, "at": 0.0, "busy": False, "thread": None, "wseq": 0, "dseq": 0, "fails": 0, "slow": 0}
_SCANNING = -1.0     # 走査中の _cache["t"]（古い扱い）。走査の間に t=0（無効化）が来たら、その結果を新鮮と言わない
# R115-S1b: 走査が終わった（値・busy が変わった）合図。SSE の poke の前に新しい値を待つ _wait_fresh が使う（ロックは _lock）
_scan_done = threading.Condition(_lock)
POKE_FRESH_WAIT = 2.0
# 反証 R115 #2: 走査し直しが POKE_FRESH_WAIT に間に合わずに先に送った poke は、走査し直しが終わったら同じ seq でもう 1 回送る
# （UI は poke ごとに取り直す）。追うのは POKE_FOLLOW_WAIT 秒まで（UI のポーリングが 15 秒）・購読キューを TICK 秒おきに見る
POKE_FOLLOW_WAIT = 15.0
POKE_FOLLOW_TICK = 0.1
# 反証 R115 #5: これを超えた走査は「office の走査が遅い」を 1 行ログに出して数える。1 秒おきのプローブは SWR の速い道
# （STALE_MAX の内側＝前の値を即返す）しか通らず走査の遅さを測れない＝受け入れの「1 秒超 0 回」は走査の側で数える
SCAN_SLOW = 1.0


def _invalidate_cache():
    with _lock:
        _cache["t"] = 0.0


def _mark_written():
    """ローカルの書き込み（設定・送信履歴）の直後に **`_lock` の中で**呼ぶ。R115-S1: 次の office_json は書き込みの後に
    始めた走査の値を返す（read-your-writes＝言語を切り替えた直後の画面が前の言語に戻らない）。古い値を返す SWR は
    イベント（_invalidate_cache）と時間切れのときだけ。"""
    _cache["t"] = 0.0
    _SCAN["wseq"] += 1


# R103-5: AI サービス・API の鍵の名前は provider_registry が正本（新しいプロバイダは表に 1 行足すだけで保存できる）
_KEY_NAMES = frozenset({"OPENAI_API_KEY", "X_BEARER_TOKEN"}) | status_board.provider_registry.KEY_NAMES
_KEY_VALUE = re.compile(r"^[A-Za-z0-9%_\-\.=/+]{20,300}$")


# 掟: レイアウトはローカル設定＝office_json に混ぜない（中継に載せない）。
def _office_secrets_file():
    return _HOME / ".claude" / "office_secrets"


def _office_key_line(name):
    """office_secrets の対象行だけを読み、(行の有無, 値) を返す。"""
    target_name = name
    found = False
    value = ""
    try:
        for line in _office_secrets_file().read_text(encoding="utf-8").splitlines():
            line_name, sep, candidate = line.partition("=")
            if sep and line_name == target_name:
                found = True
                value = candidate
    except (OSError, UnicodeError):
        pass
    return found, value


def _openai_key_line():
    """後方互換用に OpenAI APIキーだけを読む。"""
    return _office_key_line("OPENAI_API_KEY")


def keys_status():
    """ローカル連携状況。秘密値は masked 以外を返さない。"""
    key_values = {name: _office_key_line(name)[1] for name in _KEY_NAMES}

    def masked(name):
        value = key_values[name]
        # 手編集された短い値は全体露出を避けるため表示しない。UIから保存した値は常に20文字以上。
        return f"{value[:5]}…{value[-4:]}" if len(value) >= 20 else ""

    # 掟: このデータを office_json/status_board に混ぜない（中継漏洩防止）。
    # R66: hint/ph(キー形式の例)/getFrom(発行場所) の文言はここが正本（L_now ja/en）。
    # UIは group A(auto/cli=設定不要・キー入力UIを出さない) / B(key=キーを貼る) に分けて描く。
    claude_connected = PROJECTS.is_dir()
    return {"providers": [
        {
            "id": "claude", "label": "Claude Code", "mode": "auto",
            "connected": claude_connected,
            "hint": (L_now("/login でアカウントを切り替えて使うと、消費は自動で別々に記録されます",
                           "Switch accounts with /login — usage is recorded per account automatically")
                     if claude_connected else
                     L_now("ターミナルで claude を使うと自動でつながります（設定不要）",
                           "Connects automatically once you use claude in a terminal")),
        },
        {
            "id": "codex", "label": "Codex", "mode": "cli",
            "connected": (_HOME / ".codex" / "auth.json").is_file(),
            "hint": L_now("ターミナルで codex にログインすると自動でつながります",
                          "Connects automatically once you log in with codex in a terminal"),
        },
        {
            "id": "gemini", "label": "Gemini CLI", "mode": "cli",
            "connected": (_HOME / ".gemini" / "oauth_creds.json").is_file(),
            "hint": L_now("gemini CLI のログイン状態を表示します",
                          "Shows the gemini CLI login status"),
        },
        {
            "id": "openai_key",
            "label": L_now("OpenAI APIキー（キャラ画像生成）", "OpenAI API key (character art)"),
            "mode": "key",
            "connected": bool(key_values["OPENAI_API_KEY"]),
            "masked": masked("OPENAI_API_KEY"),
            "hint": L_now("➕新プロジェクトのキャラ画像生成に使います",
                          "Used to generate character art for ➕ new projects"),
            "ph": "sk-…", "getFrom": "platform.openai.com/api-keys",
        },
        {
            "id": "x_api",
            "label": L_now("X API（使用量の自動取得）", "X API (usage auto-fetch)"),
            "mode": "key",
            "connected": bool(key_values["X_BEARER_TOKEN"]),
            "masked": masked("X_BEARER_TOKEN"),
            "hint": L_now("Bearer Token（読み取り専用でOK）で使用量を取得します",
                          "Fetches usage with a Bearer token (read-only is fine)"),
            "ph": L_now("AAAA…（Bearer Token）", "AAAA… (Bearer token)"),
            "getFrom": "developer.x.com",
        },
        # R103-5: AI サービス・API の行は provider_registry から作る（keyName＝保存する鍵の名前・kind・measures）
        *[{"id": pr["id"], "label": L_now(*pr["panel"]), "mode": "key", "kind": pr["kind"],
           "measures": list(pr["measures"]), "keyName": pr["key"],
           "connected": bool(key_values[pr["key"]]), "masked": masked(pr["key"]),
           "hint": L_now(*pr["hint"]), "ph": pr["ph"], "getFrom": pr["getFrom"],
           "budget": pr["id"] in status_board.API_PROVIDER_IDS}
          for pr in status_board.provider_registry.PROVIDERS],
    ]}


_PROVIDER_TEST_AT = {}


def provider_test(data):
    """R103-5: POST /api/providers/test {id, value?}。保存の前に 1 回だけ相手へ問い合わせて「つながるか」を返す。
    value 無し＝保存済みの鍵で。鍵は応答・ログに出さない（結果は ok と言葉だけ）。同じプロバイダは 3 秒に 1 回。"""
    reg = status_board.provider_registry
    pid = data.get("id") if isinstance(data, dict) else None
    pr = reg.spec(pid) if isinstance(pid, str) else None
    if not pr:
        return False, "プロバイダが不正です", {}
    value = data.get("value")
    if value in (None, ""):
        value = _office_key_line(pr["key"])[1]
        if not value:
            return False, L_now("鍵がまだ保存されていません", "No key saved yet"), {}
    elif not isinstance(value, str) or not _KEY_VALUE.fullmatch(value):
        return False, "キー値の形式が不正です", {}
    now = time.time()
    with _lock:
        if now - _PROVIDER_TEST_AT.get(pid, 0) < 3:
            return False, L_now("少し待ってからもう一度", "Wait a moment and try again"), {}
        _PROVIDER_TEST_AT[pid] = now
    fake = os.environ.get("OFFICE_FAKE_PROVIDER_TEST")      # テスト専用（UI スモークが外へ問い合わせない）: ok / fail
    if fake in ("ok", "fail"):
        ok, msg = (True, L_now("つながりました（テスト）", "Connected (test)")) if fake == "ok" else \
            (False, reg.error_text("HTTP 401", L_now("ja", "en") == "ja"))
    else:
        try:
            ok, msg = reg.test(pid, value, status_board._fetch_json, status_board.api_fetcher(pid), now,
                               lang_ja=L_now("ja", "en") == "ja")
        except Exception:                                   # 例外の本文（鍵を含みうる）は返さない・応答は必ず JSON
            ok, msg = False, reg.error_text("", L_now("ja", "en") == "ja")
    return True, "", {"result": {"ok": bool(ok), "message": msg}}


def set_office_key(name, value):
    """許可済みのキーを office_secrets へ原子的に保存する。値は応答・ログへ出さない。
    R65: value="" は解除＝該当行を削除する（存在しないキーの解除は冪等に成功。
    20文字以上のバリデーションは非空値のみに適用）。"""
    if not isinstance(name, str) or name not in _KEY_NAMES:
        return False, "キー名が不正です"
    delete = value == ""
    if not delete and (not isinstance(value, str) or not _KEY_VALUE.fullmatch(value)):
        return False, "キー値の形式が不正です"

    target = _office_secrets_file()
    tmp = target.with_name(f".{target.name}.tmp")
    with _lock, _file_flock(target):
        try:
            try:
                lines = target.read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                lines = []

            if delete:
                updated = [line for line in lines
                           if line.partition("=")[:2] != (name, "=")]
            else:
                replacement = f"{name}={value}"
                updated = []
                replaced = False
                for line in lines:
                    if line.partition("=")[:2] == (name, "="):
                        if not replaced:
                            updated.append(replacement)
                            replaced = True
                    else:
                        updated.append(line)
                if not replaced:
                    updated.append(replacement)

            tmp.write_text("\n".join(updated) + ("\n" if updated else ""),
                           encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
            os.chmod(target, 0o600)
        except (OSError, UnicodeError):
            return False, "キーを保存できませんでした"
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return True, (L_now("解除しました", "removed") if delete
                  else L_now("保存しました", "saved"))


def office_json():
    """いまの office（CACHE_SEC 秒のキャッシュ）。R115-S1: 走査の間 `_lock` を握らない（全 request thread が待っていた）。
    新鮮 → そのまま返す／古くて前の値がある → daemon（_SWR）では裏で 1 本だけ走査を起こして前の値を即返す（鮮度は generatedAt）／
    値が無い（冷間）・前の値がローカルの書き込みより前・STALE_MAX より古い・_SWR でない（relay_agent・tests・--dump）
    → 呼び手が走査する（同時の呼び手は同じ 1 回の結果を受け取る）。"""
    with _lock:
        data = _cache["data"]
        now = time.time()
        if data is not None and now - _cache["t"] <= CACHE_SEC:
            return data
        seq = _SCAN["seq"]
        stale_ok = (_SWR and data is not None and _SCAN["dseq"] == _SCAN["wseq"]
                    and now - _SCAN["at"] <= STALE_MAX)
        kick = stale_ok and not _SCAN["busy"]
        if kick:
            _SCAN["busy"] = True
    if not stale_ok:
        return _scan_into_cache(seq)
    if kick:
        try:
            th = threading.Thread(target=_revalidate, args=(seq,), name="office-scan", daemon=True)
            _SCAN["thread"] = th
            th.start()
        except RuntimeError:                    # スレッドを起こせない＝前の値を返し、次の呼び出しで再試行
            with _lock:
                _SCAN["busy"] = False
    return data


def _scan_into_cache(seq, bg=False):
    """走査して `_cache` に置き、その結果を返す（single flight＝走査は同時に 1 本）。走査を待っている間に別の走査が
    終わったら（seq が進んだら）その結果を返す＝冷間の同時呼び出しは 1 回の走査を共有する（その走査の途中にイベントの
    無効化が来ていても。無効化は次の呼び出しが拾う）。ただしローカルの書き込みより前に始めた走査の結果は共有しない。
    走査の例外は前の値と時刻を保ったまま呼び手へ（fails を 1 つ進める）。SCAN_SLOW 秒を超えた走査は 1 行ログに出して
    slow を数える（bg＝裏の走査・それ以外は呼び手が待った同期の走査）。"""
    with _scan_lock:
        with _lock:
            data = _cache["data"]
            if data is not None and _SCAN["dseq"] == _SCAN["wseq"] and (
                    _SCAN["seq"] != seq or time.time() - _cache["t"] <= CACHE_SEC):
                return data
            before = _cache["t"]
            _cache["t"] = _SCANNING
            wseq = _SCAN["wseq"]
        started = time.monotonic()
        try:
            data = scan_office()
        except BaseException:
            with _lock:
                _SCAN["fails"] += 1
                if _cache["t"] == _SCANNING:
                    _cache["t"] = before
                _scan_done.notify_all()
            raise
        took = time.monotonic() - started
        with _lock:
            done = time.time()
            _cache["data"] = data
            _SCAN.update(seq=_SCAN["seq"] + 1, at=done, dseq=wseq, slow=_SCAN["slow"] + int(took > SCAN_SLOW))
            if _cache["t"] == _SCANNING:        # 走査の間に無効化（t=0）が来ていれば古いまま＝次の呼び出しで走査し直す
                _cache["t"] = done
            _scan_done.notify_all()
    if took > SCAN_SLOW:
        print(f"⚠ office の走査が遅い: {took:.2f} 秒（{'裏' if bg else '同期'}）", file=sys.stderr, flush=True)
    return data


def _revalidate(seq):
    """裏の走査（_SWR のときだけ office_json が 1 本起こす）。失敗しても前の値は保ち、旗を戻して次の呼び出しで再試行する。"""
    try:
        _scan_into_cache(seq, bg=True)
    except Exception as e:                      # noqa: BLE001 - 裏の走査は request thread を巻き込まない
        print(f"⚠ office の裏の走査が失敗（前の値を返し続け、次の呼び出しで再試行）: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
    finally:
        with _lock:
            _SCAN["busy"] = False
            _scan_done.notify_all()


def _wait_fresh(timeout):
    """R115-S1b: SSE の poke（UI はこれを受けて /api/office を取り直す）の前に、無効化された値（t=0）・走査中（_SCANNING）が
    走査し直されるのを待つ（最大 timeout 秒・走査が起きていなければ 1 本起こす）。office_events._ingest は「キャッシュを失効させて
    から poke」の順を守る（Astra レビュー）＝poke の後の取り直しはイベントの後の値を受け取る、という約束を SWR でも保つ。
    待つのは SSE の thread だけ（GET は待たせない）。時間切れだけで古い値（t>0）は待たない。旗 OFF は何もしない。
    反証 R115 #1: 待つ間に走査が失敗したら（fails が進んだら）起こし直さずに False（再試行は次の GET）。前は失敗した走査を
    期限まで起こし直し続けた＝走査が毎回落ちる状態（UTF-8 でない office_config.json・手編集の型の誤り）では poke 1 回で
    数万回の走査とログ数 MB・CPU 1 コア。今、1 回の待ちで起こし直すのは「走査は成功したが、その途中に次の失効が来た」ときだけ。"""
    if not _SWR:
        return True
    deadline = time.monotonic() + timeout
    with _scan_done:
        fails = _SCAN["fails"]
        while _cache["t"] <= 0.0:
            if _SCAN["fails"] != fails:
                return False
            if not _SCAN["busy"]:
                _SCAN["busy"] = True
                try:
                    th = threading.Thread(target=_revalidate, args=(_SCAN["seq"],), name="office-scan", daemon=True)
                    _SCAN["thread"] = th
                    th.start()
                except RuntimeError:
                    _SCAN["busy"] = False
                    return False
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            _scan_done.wait(left)
    return True


def _scan_marks():
    """(終わった走査の数, 失敗した走査の数)＝poke の追いかけ（_fresh_since）の起点。"""
    with _lock:
        return _SCAN["seq"], _SCAN["fails"]


def _fresh_since(marks):
    """反証 R115 #2: 時間切れで先に送った poke を追いかけるかの判定（SSE の thread が POKE_FOLLOW_TICK 秒おきに呼ぶ・走査は起こさない）。
    True＝起点の後に走査が成功し、値が失効していない（t>0 は失効の後に始めた走査の値＝取り直しはイベントの後の値）／
    False＝起点の後に走査が失敗した（追わない・再試行は次の GET）／None＝まだ。失敗が前の時刻（t>0）を戻しても成功とは言わない。"""
    seq, fails = marks
    with _lock:
        if _SCAN["seq"] != seq and _cache["t"] > 0.0:
            return True
        if _SCAN["fails"] != fails:
            return False
        return None


def external_openclaw_json(now=None):
    """OpenClaw接続状態のビュー（R42.3で openclaw_source 直結・最大60秒キャッシュ）。
    UIの接続バナー用＝要約のみ（employees本体は office_json 経由で運ぶ）。"""
    current = float(time.time() if now is None else now)
    cached_at = _openclaw_cache["at"]
    if (_openclaw_cache["data"] is not None and cached_at is not None
            and 0 <= current - cached_at < _OPENCLAW_CACHE_SEC):
        return _openclaw_cache["data"]
    emps, meta = openclaw_source.openclaw_employees(_HOME, current, lang=office_lang())
    data = {
        "connected": bool(meta.get("connected")),
        "reason": meta.get("reason") or "",
        "site": meta.get("site") or "",
        "employees": [{"session": e["session"], "disp": e["disp"],
                       "state": e["state"], "verb": e["verb"]} for e in emps],
    }
    _openclaw_cache["at"] = current
    _openclaw_cache["data"] = data
    return data


def _record_instruction_history(session, text):
    """投函履歴に1行追記（表示名は直近スキャンから引く）。
    RMW を _lock→flock でプロセス間直列化（daemon/dev/relay_agent/mcp_office 併走の lost update 防止）。
    書きは tmp+rename の原子置換＝ロック無しの表示読者(scan_office→load_history)が破断ファイルを見ない。"""
    disp = ""
    data = _cache.get("data") or {}
    for e in data.get("employees", []):
        if e["session"] == session:
            disp = e["disp"]
            break
    with _lock, _file_flock(HISTORY_FILE):
        h = load_history()
        h.append({"session": session, "disp": disp, "text": text, "ts": time.time()})
        tmp = HISTORY_FILE.with_name(f".{HISTORY_FILE.name}.tmp")
        tmp.write_text(json.dumps(h[-50:], ensure_ascii=False), encoding="utf-8")
        tmp.replace(HISTORY_FILE)
        _mark_written()


# R90-D10: Codex CLI のセッション（session="cx-<thread id>"）への配達。
# Stop hook（office_inbox）は Claude Code 固有の経路なので使えない。Codex CLI 0.149+ の
# `codex queue --thread <id> --message <text>` が「実行中セッションへ外部から指示を積む」公式の口。
#   - argv 固定・shell=False・timeout・start_new_session（office_actions と同じ Popen の掟）
#   - text は `--message=<text>` の結合形で渡す（先頭が `-` の本文をオプションと誤認させない）
#   - rc≠0 は正直に失敗を返す（セッション未起動＝届かない。inbox に溜めて「あとで届く」ふりをしない）
#   - 常駐（launchd）の PATH には codex が無いことが多いので実体を自前で解決する
CODEX_QUEUE_TIMEOUT = float(os.environ.get("OFFICE_CODEX_QUEUE_TIMEOUT") or 20)
SSE_WRITE_TIMEOUT = float(os.environ.get("OFFICE_SSE_WRITE_TIMEOUT") or 20)   # R90-D7: 読まないクライアントを切る
_FIXED_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


class CodexUnavailable(OSError):
    """R90-D10: Codex への**一時的な**配達失敗（応答なし・起動不能）。OSError 派生にしておくと
    relay_agent の既存規則「OSError＝残置して次周で再配達（ack しない）」に乗る＝指示を失わない。
    rc≠0（セッション未起動）や入力不正は恒久＝False で返す（relay は ack して落とす）。"""


def _launch_home():
    """子に渡す HOME の 1 本（R144-M3-S2a）。_child_env・端末の子・旗の門が前後で比べる設定の道筋（子の CLI が読む
    <HOME>/.claude/settings.json・<HOME>/.codex/config.toml）は、ここから引く。OFFICE_HOME（_HOME＝この常駐が読む記録の置き場）とは別。"""
    return str(Path.home())


def _child_env(bin_):
    """子プロセスの最小 env。PATH は「実体のディレクトリ → 親の PATH → 既知の固定 dir」の順（重複除去）。
    npm 版の codex/claude は `#!/usr/bin/env node` の Node ラッパーなので、nvm 等で入れた node が
    固定 PATH から見えないと必ず失敗する（Astra レビュー指摘）。親の PATH を残せば daemon（launchd）
    でも plist の PATH が引き継がれる。秘密になりうる他の env は渡さない。HOME は _launch_home。"""
    dirs = []
    for d in ([os.path.dirname(bin_)] if bin_ else []) + os.environ.get("PATH", "").split(":") + list(_FIXED_PATH):
        if d and d not in dirs:
            dirs.append(d)
    node = shutil.which("node")
    if node and os.path.dirname(node) not in dirs:
        dirs.append(os.path.dirname(node))
    return {"PATH": ":".join(dirs), "HOME": _launch_home(), "LANG": "en_US.UTF-8", "TERM": "dumb"}


def _run_child(argv, timeout, cwd=None):
    """argv 固定・shell=False・独立プロセスグループで実行し (rc, stdout, stderr) を返す。
    タイムアウト時は**プロセスグループごと** SIGKILL（npm ラッパーが spawn する実体＝孫まで止める）して
    subprocess.TimeoutExpired を上げる。OSError（起動不能）はそのまま上げる。"""
    proc = subprocess.Popen(argv, cwd=cwd, shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, start_new_session=True, env=_child_env(argv[0]))
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        raise
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

_CODEX_BIN_CANDIDATES = ("~/.npm-global/bin/codex", "/opt/homebrew/bin/codex", "/usr/local/bin/codex")


def _codex_bin():
    """codex の実体。OFFICE_CODEX_BIN（テスト注入口）> PATH > 既知の置き場。無ければ None。"""
    override = os.environ.get("OFFICE_CODEX_BIN")
    if override:
        return override if os.access(override, os.X_OK) else None
    found = shutil.which("codex")
    if found:
        return found
    for cand in _CODEX_BIN_CANDIDATES:
        p = os.path.expanduser(cand)
        if os.access(p, os.X_OK):
            return p
    return None


def _deliver_codex(session, text):
    thread = session[3:]
    if not re.fullmatch(r"[A-Za-z0-9-]{4,61}", thread):
        return False, "session id が不正です"
    fake = os.environ.get("OFFICE_FAKE_CODEX")
    if fake:
        Path(fake).write_text(json.dumps({"thread": thread, "text": text}, ensure_ascii=False),
                              encoding="utf-8")
        _record_instruction_history(session, text)
        return True, L_now("Codex のキューに積みました（次のターンで読まれます）",
                           "Queued to Codex (read on its next turn)")
    bin_ = _codex_bin()
    if not bin_:
        # 未導入は恒久（再試行しても直らない）＝False で返す
        return False, L_now("codex コマンドが見つかりません（Codex CLI が未導入か PATH 外）",
                            "codex CLI not found (not installed or outside PATH)")
    argv = [bin_, "queue", "--thread", thread, "--message=" + text]
    try:
        rc, _out, _err = _run_child(argv, CODEX_QUEUE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise CodexUnavailable("codex queue timed out")
    except OSError as e:
        raise CodexUnavailable(f"codex queue could not start: {e}")
    if rc != 0:
        return False, L_now("Codex へ届けられませんでした（セッションが起動していない可能性）",
                            "Could not reach Codex (the session may not be running)")
    _record_instruction_history(session, text)
    return True, L_now("Codex のキューに積みました（次のターンで読まれます）",
                       "Queued to Codex (read on its next turn)")


# R126: post_instruction の呼び手。local＝Mac の画面（/api/instruct・loopback＋CSRF）・relay＝スマホ（署名を確かめた中継の封筒）・
# mcp＝セッション（MCP の office_instruct）。Bot（bot-）へ渡せるのは office_door.HUMAN_SRCS（local・R127 から relay も）だけ
# ＝セッションの文を Bot に入れない。
INSTRUCT_SRCS = ("local", "relay", "mcp")

# ── R142-S2a: 受信箱は追記（1 会話 1 ファイルの上書きをやめる）─────────────────────────
# 形と掟の正本= .claude/rules/hooks.md。配る・領収を書く・消すのは hooks/office-inbox-wait.sh（同じロック・同じ id の決まり）。
INBOX_SEP = "\n\n---\n\n"          # `text`（古い hook が読む全文）で items の本文をつなぐ区切り線
INBOX_TEXT_MAX = 4000              # 1 通の上限（post_instruction の頭の確かめ）＝hook が 1 回に渡す本文の上限（DELIVER_MAX）と同じ値
# あふれの守り（見直し H2）: 書き手は「未配達と合わせて 4000 字」では断らない（1 回に渡す量は hook が 4000 字までに分ける）。
# 断るのは未配達をつないだ `text` が INBOX_QUEUE_MAX 字を超える・未配達が INBOX_ITEMS_MAX 件を超えるときだけ。
# 満杯でもファイルは hook の読む上限（_INBOX_READ_MAX）を必ず下回る: JSON の逃がしで膨らむ最悪（制御文字＝1 字 6 バイト）でも
# 本文は `text` と items の 2 か所＝12 バイト/字×40,000 字＋1 件あたりの枠（id・ts・src）×200 件＝約 0.5MB（テストで固定）。
INBOX_QUEUE_MAX = 40000
INBOX_ITEMS_MAX = 200
INBOX_DELIVERED = ".delivered"     # 領収のフォルダ（hook が配った id ごとに空のファイル・フォルダ 0700／ファイル 0600）
_INBOX_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")   # hook と同じ（id は領収のファイル名になる）
_INBOX_READ_MAX = 1 << 20          # hook と同じ（これを超える受信箱は壊れ扱い＝書き手は新規として置く・hook は消す）
# 書き手のロック待ちの上限（20ms おきに 150 回＝合計 約 3 秒）。hook や別の書き手がロックを握ったまま止まっても、
# 投函が全部の会話で止まり続けない（取れなければ InboxBusy＝一時の拒否）。
INBOX_LOCK_TRIES = 150
INBOX_LOCK_STEP = 0.02


class InboxFull(OSError):
    """R142-S2a: まだ届いていない指示が多すぎる（あふれの守り＝未配達をつないだ `text` が INBOX_QUEUE_MAX 字・
    または未配達が INBOX_ITEMS_MAX 件を超える）＝一時の拒否。
    中継（src="relay"）にだけ例外で返す＝relay_agent の「OSError は残置して次周で再配達」に乗る
    （ok=False は中継が恒久の不正として捨てる＝一時の拒否に使わない・正本 4 節 #14 と同じ流儀）。"""


class InboxBusy(OSError):
    """R142-S2a: 受信箱のロックが上限（約 3 秒）までに取れない（hook・掃除・別の書き手が握ったまま）＝一時の拒否。
    InboxFull と同じ流儀: 中継（src="relay"）にだけ例外で返す（ack せず残置して次周で再配達）・local と mcp は (False, 理由)。"""


def _inbox_lock():
    """受信箱の 1 本のロック（INBOX/_inbox.lock・0600）。全部の書き手（常駐のスレッド・中継の配達員・MCP＝別プロセス）が
    「読む→足す→置き換える」をこの中で 1 まとまりに行う。hook は「読む→出力→領収→消す」を、掃除は古さの確かめと消すのを
    同じファイルの flock の中で行う。書き手は待ち続けない（`with _inbox_lock() as got:`・got が偽＝約 3 秒で取れなかった）。"""
    return office_common.try_flock(INBOX / "_inbox", tries=INBOX_LOCK_TRIES, wait=INBOX_LOCK_STEP)


def _inbox_try_lock():
    """掃除のロック（hook と同じ作法＝すぐ取れなければ 50ms おきに 8 回まで・取れなければ今回は消さない）。"""
    return office_common.try_flock(INBOX / "_inbox", tries=8, wait=0.05)


def _inbox_delivered(item_id):
    return os.path.lexists(INBOX / INBOX_DELIVERED / item_id)


def _inbox_item_id(session, req_id):
    """1 通ごとの id。req_id（中継の再配達でも同じ値）があれば会話と合わせた hash＝同じ投函を二度足さない。無ければ乱数。"""
    if req_id is None or str(req_id) == "":
        return secrets.token_hex(16)
    raw = f"aioffice-inbox\n{session}\n{req_id}".encode("utf-8", "surrogatepass")
    return hashlib.sha256(raw).hexdigest()[:32]


def _inbox_legacy_id(doc):
    """items の無い古い形（1 通だけ・前の版の書き手）の id。hook も同じ式で作る＝古い形を配っている最中に
    書き手が items へ写しても、領収で二重に配らない。"""
    raw = json.dumps([doc.get("ts"), doc.get("text")], ensure_ascii=True)
    return "l" + hashlib.sha256(raw.encode("ascii")).hexdigest()[:31]


def _inbox_pending(path, now):
    """受信箱の未配達を読む（_inbox_lock の中で呼ぶ）。→ (まだ配る items, ファイルにある全部の id)。
    無い（FileNotFoundError だけ）・リンク（辿らない）・JSON や形の壊れ＝([], 空)＝新規として置く。
    それ以外の OSError（権限・fd の枯渇・入出力の失敗。読み込みの途中も）は握らずに上げる＝積んだ未配達を黙って上書きしない。
    期限切れ・領収済み・形の違う item は落とす（hook の配る決まりと同じ）。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)    # リンクは辿らない（hook と同じ）
    except FileNotFoundError:
        return [], set()                            # 無い（ふつう）
    except OSError as e:
        if e.errno == errno.ELOOP:                  # リンク＝壊れと同じ扱い（rename はリンク自身を置き換える）
            return [], set()
        raise
    with os.fdopen(fd, "rb") as f:
        raw = f.read(_INBOX_READ_MAX + 1)           # 読み込みの途中の失敗も上げる
    if len(raw) > _INBOX_READ_MAX:
        return [], set()
    try:
        doc = json.loads(raw.decode("utf-8"))
        if not isinstance(doc, dict):
            return [], set()
        ttl = float(doc.get("ttl") or 0)
        top = float(doc.get("ts") or 0)
    except (ValueError, TypeError, ArithmeticError, RecursionError):
        return [], set()
    rows = doc.get("items")
    if not isinstance(rows, list):                  # 古い形＝`text` が 1 通
        rows = [{"id": _inbox_legacy_id(doc), "text": doc.get("text"), "ts": top}]
    keep, seen = [], set()
    for it in rows:
        try:
            iid, text = it.get("id"), it.get("text")
            ts = float(it.get("ts") or 0) or top
        except (AttributeError, ValueError, TypeError, ArithmeticError):
            continue
        if not (isinstance(iid, str) and _INBOX_ID_RE.fullmatch(iid)
                and isinstance(text, str) and text.strip()) or iid in seen:
            continue
        seen.add(iid)
        if (ttl > 0 and ts > 0 and now - ts > ttl) or _inbox_delivered(iid):
            continue
        src = it.get("src")
        keep.append({"id": iid, "text": text, "ts": ts, "src": src if src in INSTRUCT_SRCS else None})
    return keep, seen


def _post_inbox(session, text, src, req_id):
    """普通の Claude 宛の投函（R142-S2a）。未配達があれば上書きせず items に足す。→ (ok, msg)
    1 回に渡す量は hook が先頭から 4000 字までに分ける＝ここは「未配達と合わせて 4000 字」では断らない（見直し H2）。
    一時の拒否（InboxBusy＝ロックが約 3 秒で取れない／InboxFull＝あふれの守り＝未配達が INBOX_QUEUE_MAX 字・
    INBOX_ITEMS_MAX 件を超える）は、中継にだけ例外で返し（relay_agent が ack せず残置して次周で再配達）、
    local と mcp には (False, 理由)＝画面と MCP に理由が出る。"""
    INBOX.mkdir(parents=True, exist_ok=True)
    target = INBOX / f"{session}.json"
    item_id = _inbox_item_id(session, req_id)
    now = time.time()
    dup = False
    try:
        with _inbox_lock() as got:
            if not got:
                raise InboxBusy(L_now("いま受信箱が混んでいます。もう一度送ってください",
                                      "The inbox is busy right now. Send this again"))
            keep, seen = _inbox_pending(target, now)
            # 同じ req_id の再投函（中継の再配達）＝足さない（未配達の items にある・または領収がある）
            dup = req_id is not None and str(req_id) != "" and (item_id in seen or _inbox_delivered(item_id))
            if not dup:
                items = keep + [{"id": item_id, "text": text, "ts": now, "src": src}]
                # `text`（古い hook が読む欄）は今までどおり未配達の全文の連結（4000 字を超えてよい）
                joined = INBOX_SEP.join(it["text"] for it in items)
                if len(joined) > INBOX_QUEUE_MAX or len(items) > INBOX_ITEMS_MAX:
                    raise InboxFull(L_now(
                        f"まだ届いていない指示が多すぎます（{INBOX_ITEMS_MAX} 件・合わせて {INBOX_QUEUE_MAX} 字まで）。"
                        "届いてからもう一度送ってください",
                        f"Too many instructions have not been delivered yet (up to {INBOX_ITEMS_MAX} items, "
                        f"{INBOX_QUEUE_MAX} characters in total). Send this again after they are delivered"))
                # R79: TTL を持たせる（期限切れは hook と掃除役が捨てる＝閉じたセッション宛の古い指示が突然実行されない）。
                # 書き手ごとに別の一時ファイル＋原子的な置き換え（hook は rename の前後どちらかの全体だけを読む）。
                office_common.atomic_write_json(target, {
                    "text": joined, "ts": now, "from": "office", "ttl": INBOX_TTL,
                    "items": items, "ids": [it["id"] for it in items]})
    except (InboxBusy, InboxFull) as e:
        if src == "relay":
            raise
        return False, str(e)
    if dup:
        return True, "投函しました"
    try:
        _record_instruction_history(session, text)
    except OSError as e:
        # 受信箱へは置けた＝投函は成功。ここで失敗を返すと中継が同じ指示を再配達し、追記が二重になる
        print(f"⚠ 送信履歴を書けない（投函は済み）: {type(e).__name__}", file=sys.stderr, flush=True)
    return True, "投函しました"


def post_instruction(session, text, *, src, req_id=None):
    """指示を投函（Stop hook の office-inbox-wait.sh が配達する）。
    R42.5: oc-宛（OpenClaw・別Mac）は office_inbox でなく OC_OUTBOX へ＝relay_agent が
    中継の site=macmini キューへ署名転送する（バリデーション・履歴は両経路共通）。
    R126: `src`（誰が投函したか）はキーワード専用・既定値なし（write_approval_reply と同じ流儀＝呼び忘れた経路が
    黙って「人」にならない）。bot-（出勤の口の Bot）宛は口の inbox へ＝人の呼び手（office_door.HUMAN_SRCS）だけ。
    R127: req_id は投函 1 回分の冪等の id（同じ id の再投函は足さずに成功＝中継の再配達で二重に入れない）。作るのは relay_agent だけ
    （スマホの封筒の鍵＝端末と nonce から。bot- 宛も普通の Claude 宛も封筒 1 通ずつ＝封筒 1 通の鍵の hash・
    鍵の無い封筒は渡さない）。local と mcp は渡さない（1 通ごとに乱数の id）。
    R142-S2a: 普通の Claude 宛は受信箱へ追記（未配達を消さない）。1 通は 4000 字まで（下の頭の確かめ）・未配達と合わせた長さでは
    断らない（1 回に渡す量は hook が 4000 字までに分ける）。一時の拒否＝あふれの守り（未配達が 40,000 字・200 件を超える＝InboxFull）・
    ロックが約 3 秒で取れない（InboxBusy）は、中継には例外（OSError の派生＝残置して次周で再配達）・ほかは (False, 理由)。"""
    if src not in INSTRUCT_SRCS:
        raise ValueError(f"unknown instruction source: {src!r}")
    if not re.fullmatch(r"[a-zA-Z0-9-]{8,64}", session or ""):
        return False, "session id が不正です"
    text = (text or "").strip()
    if not text:
        return False, "指示が空です"
    if len(text) > 4000:
        return False, "指示が長すぎます(4000字まで)"
    if "\x00" in text:
        return False, "指示に使えない文字（NUL）が含まれています"
    if _is_bot_session(session):
        # R126: セッション（MCP）の文が「人の指示」として Bot に入り、のちに中継で外へ出るのを止める（構造で）。
        # R127: スマホ（relay）も人＝相談が閉じているときの言葉は指示として口へ（開いている間は口が断る＝答えは id8 の枝だけ）。
        if src not in office_door.HUMAN_SRCS:
            office_door.audit_event("refuse", session[len(office_door.SESSION_PREFIX):], home=_HOME,
                                    op="instruct", why="src", src=src)
            return False, L_now("Bot へはセッション（MCP）からは指示できません（Mac の画面かスマホから）",
                                "Bots take instructions only from a person (the Mac screen or the phone), not from sessions")
        bot_id = office_door.bot_of_session(session)
        if bot_id is None:
            return False, "session id が不正です"
        res = office_door.instruct(bot_id, text, src=src, home=_HOME, req_id=req_id, lang=office_lang())
        if res.get("ok") and not res.get("dup"):          # 同じ封筒の再配達（dup）は履歴にも二度書かない
            _record_instruction_history(session, text)
        return bool(res.get("ok")), str(res.get("text") or "")
    if session.startswith("oc-"):
        OC_OUTBOX.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000)}-000.json"
        seq = 0
        while (OC_OUTBOX / name).exists():          # 同msの連投は連番で衝突回避
            seq += 1
            name = f"{int(time.time() * 1000)}-{seq:03d}.json"
        tmp = OC_OUTBOX / f".{name}.tmp"
        tmp.write_text(json.dumps({"session": session, "text": text, "ts": time.time()},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.rename(OC_OUTBOX / name)
        _record_instruction_history(session, text)
        return True, L_now("OpenClaw へ転送待ちに置きました（中継が配達します）",
                           "Queued for OpenClaw (the relay will deliver it)")
    if session.startswith("cx-"):
        return _deliver_codex(session, text)
    # R79: TTL を持たせる。旧実装は期限が無く、閉じたセッション宛の指示が**無期限に保留**
    # された（受信フックの寿命は最長2時間・UIの表示窓は3時間・掃除も無し）。結果
    # 「2〜3時間前に止まったセッションは画面に出るのに指示は永遠に届かず📨が残り続ける」。
    # 期限切れは hook 側と _watch_loop の掃除役が捨てる＝古い指示が突然実行されない。
    # R142-S2a: 1 会話 1 ファイルの上書きをやめて追記（届く前の 2 通目で 1 通目が消えていた）。
    return _post_inbox(session, text, src, req_id)


def answer_bot(session, data):
    """R127: Mac の質問カードから Bot（出勤の口）の相談へ答える（/api/approval/reply の bot- の枝）。→ (ok, msg, extra)。
    言葉だけ＝behavior が "deny"（カードの文章の答え）以外は断る＝allow は 400（Bot は許可を出せない・不変条件 7・監査に refuse）。
    答える相手は askId（32 桁）で 1 件に縛る＝表示していない相談・もう閉じた相談への答えは口が捨てて監査に残す（指示に落とさない）。
    掲示板（office_approvals/）は読まない・書かない。選択肢の文は口が choice に解決する。"""
    bot = session[len(office_door.SESSION_PREFIX):]
    behavior = data.get("behavior")
    if behavior not in (None, "", "deny"):
        office_door.audit_event("refuse", bot, home=_HOME, op="answer", src="local",
                                why="allow" if behavior == "allow" else "behavior")
        return False, L_now("Bot には許可を出せません（答えは言葉だけ）",
                            "A bot cannot be given permission (answer in words)"), {}
    bot_id = office_door.bot_of_session(session)
    if bot_id is None:
        return False, "session id が不正です", {}
    ask_id = data.get("askId")
    if not (isinstance(ask_id, str) and office_door.ASK_ID_RE.fullmatch(ask_id)):
        return False, L_now("画面を読み込み直してください（どの相談への答えか分かりません）",
                            "reload the page (the answer does not name its question)"), {}
    text = data.get("message")
    res = office_door.answer(bot_id, ask_id, text if isinstance(text, str) else "", src="local",
                             home=_HOME, lang=office_lang())
    if not res.get("ok"):
        return False, str(res.get("text") or ""), {}
    with _lock:
        _mark_written()           # 答えた直後の画面に、閉じた相談をもう出さない（read-your-writes）
    extra = {"kind": "question", "askId": res.get("askId")}
    if res.get("choice"):
        extra["choice"] = res["choice"]
    return True, L_now("答えを届けました", "answer delivered"), extra


# ---- R128 #4: Bot パネル（⚙ の一覧・追加・削除・消音＝Mac の前の人だけ・正本= docs/door.md §10） ----
# 一覧は GET /api/door/bots（loopback＋CSRF）。書き換えは下の 3 本の POST（_STRICT_POST＝loopback＋X-Office-Local＋Origin 必須）。
# 中継（relay_agent）・MCP・Bot の道具には道が無い（Bot の登録・削除・消音は人の操作）。入力の検査と断りの理由は office_door
#（code と人が読む文をそのまま返す）。office_json には載せない＝登録コマンドのパスも中継へ流れる経路が無い。
DOOR_BOT_ROUTES = ("/api/door/bot/add", "/api/door/bot/remove", "/api/door/bot/mute")


def door_bots_json(now=None):
    """GET /api/door/bots の中身。{ok, ledger（台帳が読めたか）, max, bots:[{bot, session, name, role, added, lastSeen, age, ask,
    unread, muted, mcp}]}。age＝最後に動いてからの秒（一度も動いていなければ None）・mcp＝その Bot を MCP として登録する 1 行
    （office_door.mcp_command＝この daemon の python3 の実体と隣の mcp_office.py・valid_id を通った id だけ）。読むだけ。"""
    now = time.time() if now is None else now
    view = office_door.bots_overview(home=_HOME, now=now)
    bots = []
    for b in view["bots"]:
        seen = b.get("lastSeen") or 0.0
        bots.append(dict(b, age=max(0, int(now - seen)) if seen > 0 else None, mcp=office_door.mcp_command(b["bot"])))
    return {"ok": True, "ledger": bool(view["ok"]), "max": view["max"], "bots": bots}


def door_bot_post(route, data):
    """POST /api/door/bot/{add,remove,mute} → (HTTP の番号, 返す JSON)。断りは 400 と {ok:false, code, error＝口の文}。
    add＝{bot, name?, role?}（同じ id は名前と役の直し）・remove＝{bot}（状態と記録も消す）・mute＝{bot, on: true|false}。"""
    lang = office_lang()
    bot = data.get("bot")
    if route == "/api/door/bot/add":
        res = office_door.add_bot(bot, data.get("name"), data.get("role"), home=_HOME, lang=lang)
        if res.get("ok"):
            res["mcp"] = office_door.mcp_command(res["bot"])
    elif route == "/api/door/bot/remove":
        res = office_door.remove_bot(bot, home=_HOME, lang=lang)
    else:
        res = office_door.set_muted(bot, data.get("on"), home=_HOME, lang=lang)
    if not res.get("ok"):
        return 400, {"ok": False, "code": str(res.get("error") or "refused"), "error": str(res.get("text") or "")}
    with _lock:
        _mark_written()           # 直した直後の /api/office に今の登録と消音を出す（read-your-writes）
    return 200, res


# ---- ➕ 新しいプロジェクト起動（P1） ------------------------------------
# 流れ: pick(フォルダ選択) → new(config先頭に登録 → Terminalでclaude起動)
# （キャラ画像の生成はR80で廃止＝3D化・モノグラム化により生成物を誰も表示しなくなったため。
#  1件あたり約$0.4の画像生成が不可視のPNGを作り続けていた）
def pick_folder():
    """フォルダ選択ダイアログ。OFFICE_PICK_DIR はテスト用の注入口（ダイアログ省略）"""
    mock = os.environ.get("OFFICE_PICK_DIR")
    if mock:
        p = Path(mock).expanduser()
        return (True, str(p)) if p.is_dir() else (False, "OFFICE_PICK_DIR が実在しません")
    try:
        r = subprocess.run(
            ["osascript", "-e",
             'POSIX path of (choose folder with prompt '
             '"AI Office: 新しいプロジェクトのフォルダを選んでください")'],
            capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"フォルダ選択を開けませんでした ({e})"
    if r.returncode != 0:
        return False, "キャンセルされました"
    path = r.stdout.strip().rstrip("/")
    return (True, path) if path and Path(path).is_dir() else (False, "フォルダを取得できませんでした")


def launch_claude(path):
    """Terminal.app 新規ウィンドウで claude を起動。OFFICE_FAKE_LAUNCH はテスト用マーカー"""
    fake = os.environ.get("OFFICE_FAKE_LAUNCH")
    if fake:
        Path(fake).write_text(path, encoding="utf-8")
        return True
    esc = path.replace("\\", "\\\\").replace('"', '\\"')
    script = ('tell application "Terminal"\n'
              '  activate\n'
              f'  do script "cd " & quoted form of "{esc}" & " && claude"\n'
              'end tell')
    try:
        r = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# ── R53: ロボ→実ターミナルジャンプ（session → 実プロセス → ホストアプリを前面へ） ──
# claude CLI プロセスはセッションIDの痕跡を持たない（transcriptのfdも掴まない・実測）。
# 対応付けは「cwd一致 ＋ プロセス起動時刻とtranscript先頭行時刻の近さ」のヒューリスティック。
# --resume 再開セッションは時刻が離れるが cwd 一致の最近接へ縮退（同cwd複数でも実用上十分）。

def _claude_procs():
    """tty付きの claude CLI プロセス一覧 [{pid,tty,started,cwd}]（bg-pty-host等のデーモン除外）。"""
    try:
        r = subprocess.run(["ps", "-eo", "pid=,tty=,lstart=,command="],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    procs = []
    for ln in r.stdout.splitlines():
        parts = ln.split(None, 7)          # pid tty [lstart=5語] command...
        if len(parts) < 8 or not parts[1].startswith("ttys"):
            continue
        cmd = parts[7]
        base = cmd.split()[0] if cmd else ""
        if base != "claude" and not base.endswith("/claude"):
            continue
        if "bg-pty-host" in cmd or "bg-spare" in cmd:
            continue
        try:
            started = time.mktime(time.strptime(" ".join(parts[2:7]),
                                                "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            started = 0.0
        cwd = ""
        try:
            out = subprocess.run(["lsof", "-a", "-p", parts[0], "-d", "cwd", "-Fn"],
                                 capture_output=True, text=True, timeout=10).stdout
            for l2 in out.splitlines():
                if l2.startswith("n"):
                    cwd = l2[1:]
        except (OSError, subprocess.TimeoutExpired):
            pass
        procs.append({"pid": parts[0], "tty": parts[1], "started": started, "cwd": cwd})
    return procs


def _match_proc(cwd, first_ts, procs):
    """cwd一致の中から起動時刻が transcript 先頭に最も近いものを選ぶ（純関数・テスト可能）。"""
    cand = [p for p in procs if p.get("cwd") and nfc(p["cwd"]) == nfc(cwd or "")]
    if not cand:
        return None
    if first_ts:
        return min(cand, key=lambda p: abs((p.get("started") or 0) - first_ts))
    return max(cand, key=lambda p: p.get("started") or 0)


def _session_meta(session):
    """(cwd, transcript先頭行のepoch秒|None) を返す。scanキャッシュ→transcript直読の順。"""
    cwd = ""
    data = _cache.get("data") or {}
    for e in (data.get("employees") or []):
        if e.get("session") == session:
            cwd = e.get("cwd") or ""
            break
    first_ts = None
    try:
        for d in PROJECTS.iterdir():
            f = d / f"{session}.jsonl"
            if f.is_file():
                with f.open(encoding="utf-8", errors="replace") as fh:
                    for ln in fh:
                        try:
                            head = json.loads(ln)
                        except json.JSONDecodeError:
                            continue
                        cwd = cwd or head.get("cwd") or ""
                        ts = head.get("timestamp")
                        if isinstance(ts, str):
                            try:
                                first_ts = time.mktime(time.strptime(
                                    ts[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                            except ValueError:
                                pass
                        break
                break
    except OSError:
        pass
    return cwd, first_ts


def _host_app(pid):
    """親プロセスを辿ってホストアプリ（.appバンドル）のパスを返す（Zed/Terminal/iTerm等）。"""
    for _ in range(8):
        try:
            out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""
        parts = out.split(None, 1)
        if len(parts) < 2:
            return ""
        ppid, comm = parts[0], parts[1]
        if ".app/" in comm:
            return comm.split(".app/")[0] + ".app"
        if ppid in ("0", "1"):
            return ""
        pid = ppid
    return ""


def _front_run(argv):
    """前面化の子（osascript／open）を 1 回起こす → (終了コード, 標準出力)。起こせない・時間切れは (None, "")。"""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return r.returncode, r.stdout or ""


def _front_app(app, tty=""):
    """ホストアプリ（.app の道筋）を前面へ。Terminal.app はその tty のタブまで選ぶ。字は送らない。
    → (ok, アプリの名前か理由, 確かめた)。ok は今までの意味（前面化の子を起こせた）・確かめた＝終了コード 0（Terminal で
    tty を指したときはタブが見つかった印 "ok" も）＝R142-S3a の tmux の枝はこれが真のときだけ窓を選ぶ。
    OFFICE_FAKE_FRONT はテスト用（osascript／open を起こさず、印のファイルへ {app, tty} を 1 行足すだけ＝確かめた扱い）。"""
    name = Path(app).stem if app else ""
    m = re.fullmatch(r"(?:/dev/)?(ttys[0-9]{1,4})", tty or "")
    tty = m.group(1) if m else ""
    if not app:
        return False, L_now("ホストアプリを特定できません", "couldn't find the host app"), False
    fake = os.environ.get("OFFICE_FAKE_FRONT")
    if fake:
        try:
            with open(fake, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"app": app, "tty": tty}, ensure_ascii=False) + "\n")
        except OSError:
            return False, L_now("前面化に失敗しました", "failed to bring the app forward"), False
        return True, (name or "Terminal"), True
    if name == "Terminal":
        find_tab = ('  repeat with w in windows\n'
                    '    repeat with t in tabs of w\n'
                    f'      if (tty of t) is "/dev/{tty}" then\n'
                    '        set selected of t to true\n'
                    '        set index of w to 1\n'
                    '        return "ok"\n'
                    '      end if\n'
                    '    end repeat\n'
                    '  end repeat\n'
                    '  return "none"\n') if tty else ""
        rc, out = _front_run(["osascript", "-e", 'tell application "Terminal"\n  activate\n' + find_tab + 'end tell'])
        confirmed = rc == 0 and (not tty or out.strip() == "ok")
    else:
        rc, out = _front_run(["open", app])
        confirmed = rc == 0
    if rc is None:
        return False, L_now("前面化に失敗しました", "failed to bring the app forward"), False
    return True, (name or "Terminal"), confirmed


# R142-S3a: ［ターミナルを前へ］の tmux の枝で前へ出せなかった理由（office_hosts.focus_plan の why）→ (ja, en)
_FOCUS_WHY = {
    "room": ("Remote Control の部屋の会話です（自分の画面はありません）",
             "this is a Remote Control room session (it has no screen of its own)"),
    "stale": ("tmux の窓を確かめられませんでした。もう一度押してください", "couldn't confirm the tmux window; try again"),
    "query": ("tmux の窓を確かめられませんでした。もう一度押してください", "couldn't confirm the tmux window; try again"),
    "own": ("アプリ専用の tmux の会話です（画面はアプリの中で開きます）",
            "this conversation lives in the app's own tmux (it opens inside the app)"),
    "no_client": ("この tmux の窓を開いている端末が見つかりません", "no terminal app is showing this tmux session"),
    "no_pane": ("tmux の窓が見つかりません", "couldn't find the tmux window"),
    "shared": ("この tmux の pane には会話が 2 本以上あります（どれの窓か決められないので前へ出しません）",
               "this tmux pane holds more than one session (can't tell whose window it is)"),
    "front": ("端末のアプリを前に出せませんでした（tmux の窓は切り替えていません）",
              "couldn't bring the terminal app forward (the tmux window was not switched)"),
    "changed": ("tmux の窓が替わりました。もう一度押してください", "the tmux window changed; try again"),
    "failed": ("tmux の窓を切り替えられませんでした", "couldn't switch the tmux window"),
    "hidden": ("ほかの pane が拡大表示されていて、この会話の pane は見えません（拡大も選んでいる pane も変えずにおきます）",
               "another pane is zoomed and this session's pane is hidden (left as it is)"),
    "pending": ("前の押下を処理中です（まだ確かめています）。少し待ってからもう一度押してください",
                "the previous press is still being processed; try again in a moment"),
}
_FOCUS_WHY_DEFAULT = ("tmux の窓を前へ出せませんでした", "couldn't bring the tmux window forward")


def _focus_why(why):
    ja, en = _FOCUS_WHY.get(why, _FOCUS_WHY_DEFAULT)
    return L_now(ja, en)


def _focus_tmux(session):
    """R142-S3a: ［ターミナルを前へ］の tmux の枝（正本= docs/hosts.md 8 節）。tmux の窓の会話なら (ok, 文)、そうでなければ None
    （下の今までの道へ）。その tmux のセッションを開いている端末のアプリを前面にし、前に出たと確かめられたときだけ、その窓を
    select-window で 1 回だけ選ぶ（宛先は =<セッション>:@<窓>・打つ直前に同じ窓かを読み取りで確かめる・同じ会話へは 2 秒に
    1 回＝間引いた回は直前の結果・アプリ専用の tmux と鍵の無い会話には打たない）。"""
    plan = office_hosts.focus_plan(session)
    if plan is None:
        return None
    if plan.get("throttled"):
        last = plan.get("result")                    # 成功と返すのは確定した ok だけ（未確定の間は「処理中」）
        if last == "ok":
            return True, "tmux"
        return False, _focus_why(last if last in ("failed", "changed") else "pending")
    if not plan.get("ok"):
        return False, _focus_why(plan.get("why"))
    ok, name, confirmed = _front_app(plan.get("app"), plan.get("tty"))
    if not (ok and confirmed):
        return False, _focus_why("front")
    result = office_hosts.select_window(session, plan)
    if result == "ok":
        return True, name
    return False, _focus_why(result if result in ("failed", "changed") else "pending")


def focus_terminal(session):
    """そのセッションが動いている実ターミナルを前面へ。(ok, message) を返す。
    R142-S3a: tmux の窓の会話は、地図（office_hosts・pid で結ぶ）で窓まで選ぶ（_focus_tmux）。
    それ以外は今までどおり: Terminal.app はタブ精度（tabのtty一致）・その他のホストアプリはアプリ前面化。
    OFFICE_FAKE_FOCUS はテスト用マーカー（osascript/psを実行しない）。"""
    fake = os.environ.get("OFFICE_FAKE_FOCUS")
    if fake:
        Path(fake).write_text(json.dumps({"session": session}), encoding="utf-8")
        return True, "FAKE"
    # R142-S3a: tmux の窓まで切り替える枝は ⚙ で入れたときだけ（既定は切ってある＝今までの道だけ・地図も引かない）
    done = _focus_tmux(session) if tmux_focus_enabled() else None
    if done is not None:
        return done
    cwd, first_ts = _session_meta(session)
    if not cwd:
        return False, L_now("このセッションの作業フォルダを特定できません",
                            "couldn't resolve this session's working directory")
    proc = _match_proc(cwd, first_ts, _claude_procs())
    if not proc:
        return False, L_now("実行中のターミナルが見つかりません（セッション終了済み?）",
                            "no running terminal found (session may have exited)")
    ok, name, _confirmed = _front_app(_host_app(proc["pid"]), proc["tty"])   # 今までの道は今までどおりの答え
    return ok, name


def project_pattern(path):
    """cwdマッチ用パターン。ホーム配下なら相対形（他Macでも同じ形になる）"""
    p = str(Path(path).expanduser().resolve())
    home = str(Path.home())
    return p[len(home) + 1:] if p.startswith(home + "/") else p


def _write_config(cfg):
    cf = config_file()
    tmp = cf.with_name(cf.name + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cf)


def set_lang(value):
    """言語設定をプロセス間で直列化して保存し、表示キャッシュを失効する。"""
    if value not in LANGS:
        return False, "lang must be ja/en"
    with _lock, _file_flock(config_file()):
        cf = config_file()
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
        except (OSError, json.JSONDecodeError):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        if not isinstance(cfg, dict):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        cfg["lang"] = value
        _write_config(cfg)
        _mark_written()
    return True, value


def set_dialog_relay(on):
    """R87: スマホの会話ビューアを許可するか（既定 OFF）。loopback+CSRF 配下からしか変えられない
    ＝遠隔から設定を変える経路は無い（許可リストと同じ思想）。"""
    if not isinstance(on, bool):
        return False, "dialogRelay must be true/false"
    with _lock, _file_flock(config_file()):
        cf = config_file()
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
        except (OSError, json.JSONDecodeError):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        if not isinstance(cfg, dict):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        cfg["dialogRelay"] = on
        _write_config(cfg)
        _mark_written()
    return True, on


# R100-1a: 封書の種類（閉じた集合）。relay_agent の DLG_KINDS と同じ値（test_relay_agent がピン）。
SEALED_KINDS = frozenset({"dialog", "term", "ask"})     # R100-1b: ask＝許可の全文（登録した端末だけ）


def _dialog_sealed(data):
    """R87: dlg-封筒（署名検証は relay_agent 側で完了済み）に応えて、会話を**封じて**返す。
    (ok, msg, extra)。err は固定 enum（dialog_seal.ERRORS）だけ＝自由文字列を中継へ出さない。

    順序（1つでも外れたら封じない）:
      形式 → session 形式 → 封緘バックエンド → 本人の許可（dialogRelay）→ 端末の失効を**再検査**
      → 同じ reqId は保存済みを返す（再配達で二重に読まない）→ transcript → page → seal → 保存 → 監査。
    **生の page を返す枝は作らない**（relay_agent に平文を載せない）。
    """
    act = data.get("action") if isinstance(data.get("action"), dict) else data
    req_id = str(act.get("reqId") or "")
    session = str(act.get("session") or "")
    device = str(data.get("device_id") or "")[:32]
    kind = act.get("kind")
    # R100-1a: 封書の種類は閉じた集合（dialog＝会話ビュー／term＝ターミナル画面）。他は恒久拒否。
    if (act.get("aioffice") != 1 or kind not in SEALED_KINDS
            or not dialog_seal.REQID_RE.match(req_id)):
        return False, "dialog request malformed", {"state": "denied"}
    if not _SESSION_ID_RE.fullmatch(session):
        return False, "bad session", {"state": "denied"}
    iat = int(time.time())

    # R100-1a: ターミナル画面は数秒おきに要求する＝同じ端末の term 封書は最新 1 通だけ残す
    # （MAX_LIVE=4 の枠を会話ビューと食い合わない）。R100-1b: 許可の全文（ask）も端末ごとに 1 通。
    replace_key = f"{kind}:{device}" if kind in ("term", "ask") else None

    def refuse(err):
        bundle = {"v": 1, "id": req_id, "e": iat + dialog_seal.BUNDLE_TTL, "err": err}
        # 端末に「理由」が届くように保存する（許可の全文の理由は急ぎ＝中継の減速中でも届ける）
        dialog_seal.store_bundle(req_id, bundle, replace_key=replace_key, urgent=kind == "ask")
        office_actions._audit({"kind": kind, "reqId": req_id, "device": device,
                               "session": session, "ts": iat, "state": err})
        return True, err, {"bundle": bundle}

    if not dialog_seal.AVAILABLE:
        return refuse("unavailable")
    config = load_config()
    # R100-1b: 許可の全文は「会話を見せる」が OFF でも、スマホから許可が ON で登録済みの端末になら見せる（_ask_sealed の門）
    if kind != "ask" and config.get("dialogRelay") is not True:
        return refuse("denied")
    dev = load_devices().get("devices", {}).get(device) if device else None
    if (not isinstance(dev, dict) or dev.get("revoked")
            or not isinstance(dev.get("secret"), str)
            or (isinstance(dev.get("expires"), (int, float)) and dev["expires"] < iat)):
        return refuse("denied")                       # 失効した端末には封を作らない（二度目の門）
    known, created = dialog_seal.reserve_dialog(req_id)
    if known is not None:
        return True, "cached", {"bundle": known}
    if not created:
        return True, "pending", {"bundle": None}      # 封緘中（次の周で出る）
    if kind == "ask":
        return _ask_sealed(act, dev, device, req_id, session, iat, refuse, replace_key)
    if session.startswith("cx-") or _is_bot_session(session):
        # R113-B-I: Codex のセッションは term（ターミナル画面）だけ開ける＝rollout は office_term.session_page →
        # source_codex_rollout が SQLite（読み取り専用）の rollout_path を ~/.codex/sessions 配下へ閉じ込めて読む。
        # R128: 出勤の口の Bot（bot-）も term だけ＝記録（~/.claude/office_door/bot/<id>.log.jsonl）を source_door_log が
        # id を確かめ・登録した Bot だけ・口のフォルダの中だけ読む（本文は封書の中だけ＝中継の平文に鍵を足さない）。
        # transcript の検索（_session_transcript）は飛ばす。dialog（会話ビュー）は従来どおり notfound。
        if kind == "term":
            return _term_sealed(None, act, dev, device, req_id, session, iat, refuse, replace_key)
        return refuse("notfound")
    p = _session_transcript(session)
    if not p:
        return refuse("notfound")
    if kind == "term":
        return _term_sealed(p, act, dev, device, req_id, session, iat, refuse, replace_key)
    depth = config.get("dialogRelayDepth", 0)
    depth = depth if isinstance(depth, int) and 0 <= depth <= 1 else 0
    nbytes = DIALOG_DEPTHS[depth][0]
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    page = dialog_page(tail_lines(p, nbytes), depth, truncated=size > nbytes)
    page.update({"session": session, "reqId": req_id, "iat": iat, "clipped": False})
    for _ in range(6):                                # 収まらなければ古い方から半分落とす
        try:
            bundle = dialog_seal.seal(dev["secret"], device, req_id, session, page, iat=iat)
            break
        except ValueError as e:
            if str(e) != "toolarge" or len(page.get("messages") or []) < 2:
                return refuse("toolarge")
            page["messages"] = page["messages"][len(page["messages"]) // 2:]
            page["clipped"] = True
    else:
        return refuse("toolarge")
    dialog_seal.store_bundle(req_id, bundle)
    office_actions._audit({"kind": "dialog", "reqId": req_id, "device": device,
                           "session": session, "ts": iat, "state": "sealed",
                           "frames": bundle["n"], "clipped": page["clipped"]})
    return True, "sealed", {"bundle": bundle}


_ACT_AFTER_RE = re.compile(r"^([1-9][0-9]{0,15}):([0-9a-f]{16})$")
_ACT_BEFORE_RE = re.compile(r"^([1-9][0-9]{0,15}):([0-9a-f]{16}):([0-9]{1,4})$")
_ACT_EMPTY = {"rows": [], "cur": None, "reset": True, "gap": False, "beg": None, "top": True}


def activity_page(qs):
    """R121: GET /api/session/activity のクエリ → (ok, 頁 | 400 の理由)。
    session（形は _SESSION_ID_RE）・after=<off>:<h16>（差分）・before=<off>:<h16>:<i>（遡り）。カーソルの検算は office_term の
    valid_after／valid_before が正本（ここは文字の形だけ）。未知 session・cx- の rollout・bot- の記録が引けない＝空の頁（200）。
    R128: bot-（出勤の口の Bot）は transcript を探さず、office_term.session_page の bot- の分岐（source_door_log）で記録を読む。"""
    session = (qs.get("session") or [""])[0]
    if not _SESSION_ID_RE.fullmatch(session or ""):
        return False, "bad session"
    raw_after, raw_before = (qs.get("after") or [""])[0], (qs.get("before") or [""])[0]
    after = before = None
    if raw_after:
        m = _ACT_AFTER_RE.fullmatch(raw_after)
        if not m:
            return False, "bad cursor"
        after = {"off": int(m.group(1)), "h": m.group(2)}
    if raw_before:
        m = _ACT_BEFORE_RE.fullmatch(raw_before)
        if not m or after is not None:
            return False, "bad cursor"
        before = {"off": int(m.group(1)), "h": m.group(2), "i": int(m.group(3))}
    own = session.startswith("cx-") or _is_bot_session(session)   # 読み手が自分で閉じ込めて読む（Codex の rollout・Bot の記録）
    path = None if own else _session_transcript(session)
    if path is None and not own:
        return True, dict(_ACT_EMPTY)
    try:
        page = office_term.session_page(session, path, after, office_actions.scrub_output, _COMMAND_NAME_RE,
                                        before=before, home=_HOME)
    except OSError:
        return True, dict(_ACT_EMPTY)
    if page is None:                                  # 遡りのカーソルが合わない（ファイルが差し替わった）＝遡りを止める
        return True, {"rows": [], "older": True, "beg": None, "top": False, "reset": False, "gap": False, "cur": None}
    return True, office_term.public(page)


def _term_sealed(path, act, dev, device, req_id, session, iat, refuse, replace_key):
    """R100-1a: ターミナル画面の 1 枚（差分カーソル付き）を封じる。行の組み立ては server/office_term.py（純関数）。
    道具の引数と結果は scrub_output を通してから載せる（封書は中継対策・伏字は端末の盗難対策）。
    R113-B-I: 頁は office_term.session_page で選ぶ（cx-＝Codex の rollout・bot-＝出勤の口の Bot の記録（R128）・path は None／
    それ以外＝閉じ込め済みの transcript）。引けない・閉じ込めの外＝FileNotFoundError＝下の OSError で notfound。"""
    try:
        if act.get("before") is not None and act.get("after") is None:
            # R104-2: 画面のいちばん上より前（開く前の行）を遡る。カーソルが合わない＝ファイルが差し替わった＝遡りを止める
            page = office_term.session_page(session, path, None, office_actions.scrub_output, _COMMAND_NAME_RE,
                                            before=act.get("before"), home=_HOME)
            if page is None:
                page = {"rows": [], "older": True, "beg": None, "reset": False, "gap": False, "cur": None}
        else:
            page = office_term.session_page(session, path, act.get("after"), office_actions.scrub_output,
                                            _COMMAND_NAME_RE, home=_HOME)
    except OSError:
        return refuse("notfound")
    page.update({"kind": "term", "v": 2, "session": session, "reqId": req_id, "iat": iat})
    # R102-3: 収まらなければ office_term.shrink の順で縮める（R113-B: kids→差分を半分→従来相当→古い差分の本文→結果の本文を 2 行
    # →古い方から半分落として gap）。回数は段の数に追従（直書きの 10 だと段を足したとき 1 行まで縮まずに toolarge）
    step = 0
    for _ in range(office_term.SHRINK_STEPS + 1):
        try:
            bundle = dialog_seal.seal(dev["secret"], device, req_id, session, office_term.public(page), iat=iat)
            break
        except ValueError as e:
            if str(e) != "toolarge" or not office_term.shrink(page, step):
                return refuse("toolarge")
            step += 1
    else:
        return refuse("toolarge")
    dialog_seal.store_bundle(req_id, bundle, replace_key=replace_key)
    office_actions._audit({"kind": "term", "reqId": req_id, "device": device,
                           "session": session, "ts": iat, "state": "sealed", "v": 2,
                           "frames": bundle["n"], "rows": len(page["rows"]), "reset": page.get("reset"),
                           "older": bool(page.get("older"))})
    return True, "sealed", {"bundle": bundle}


ASK_SEAL_ERR = {"off": "off", "not-enrolled": "unenrolled", "no-ask": "noask", "scope": "scope"}


def _ask_project(session, ask):
    """許可の範囲（登録時の projects）と突き合わせるプロジェクト ID＝掲示の cwd のフォルダ。"""
    return project_id_for(str((ask or {}).get("cwd") or ""))


def _ask_sealed(act, dev, device, req_id, session, iat, refuse, replace_key):
    """R100-1b: 許可を待っている 1 件の全文（inputCanon）を、その端末の鍵で封じる。
    門（office_approve.seal_gate）: ON・この端末のペアリングが有効（R118: 許可鍵は要らない）・掲示が生きている・範囲（projects）の中。
    封じた事実（端末・askId・iat）を seen に積む＝許可は封じてから 180 秒以内（Mac の時計）しか受け付けない。"""
    want = act.get("askId")
    asks = pending_approvals(session)
    raw = None
    for a in asks:
        if a.get("askId") and (want is None or a["askId"] == want):
            raw = _ask_raw(session, a["askId"])
            if raw:
                break
    gate = office_approve.seal_gate(device, session, raw, load_devices(), _ask_project, now=iat)
    if gate:
        return refuse(ASK_SEAL_ERR.get(gate, "denied"))
    canon = raw.get("inputCanon") if isinstance(raw.get("inputCanon"), str) else ""
    cwd = str(raw.get("cwd") or "")
    page = {"kind": "ask", "session": session, "reqId": req_id, "iat": iat,
            "askId": raw["askId"], "tool": short(str(raw.get("tool") or ""), 64),
            "inputCanon": canon, "inputSha": str(raw.get("inputSha") or "") if canon else "",
            "inputBytes": int(raw.get("inputBytes") or 0) if isinstance(raw.get("inputBytes"), int) else len(canon.encode("utf-8")),
            "cwdBase": os.path.basename(cwd.rstrip("/"))[:80], "askTs": int(float(raw.get("ts") or 0)),
            # R103-1: mac の段も全文があればそのまま（スマホは Face ID で許可・危険の理由を言葉で出す・R114 で全文を読む義務は廃止）。
            # 全文が無い（読めない・大きすぎる）ときだけ "macOnly"＝本当に Mac だけで許可する形
            "level": raw.get("level") if raw.get("level") in ("remote", "review", "mac") and canon else "mac",
            "macOnly": 0 if canon else 1,
            "reasons": [str(r)[:24] for r in (raw.get("reasons") or [])][:4],
            "tags": [str(t)[:24] for t in (raw.get("tags") or [])][:12] if raw.get("level") in ("review", "mac") else [],
            "agentId": str(raw.get("agentId") or "")[:64], "askCount": len(asks)}
    try:
        bundle = dialog_seal.seal(dev["secret"], device, req_id, session, page, iat=iat)
    except ValueError:
        return refuse("toolarge")
    # 急ぎ: 人が「スマホで確認して許可」を押して待っている＝中継の自動減速（R80）でも保留しない
    dialog_seal.store_bundle(req_id, bundle, replace_key=replace_key, urgent=True)
    office_approve.mark_seen(device, raw["askId"], iat)
    office_approve.audit({"kind": "sealed", "reqId": req_id, "device": device, "session": session,
                          "askId": raw["askId"], "tool": page["tool"], "inputSha": page["inputSha"],
                          "level": page["level"], "reasons": page["reasons"]})
    return True, "sealed", {"bundle": bundle}


def _relay_rp():
    """WebAuthn の rpId と origin＝中継の URL（~/.claude/office_relay.json）。https か localhost だけ。"""
    url, _tok = relay_config()
    try:
        from urllib.parse import urlsplit
        u = urlsplit(url)
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if not host or (u.scheme != "https" and host != "localhost"):
        return None
    origin = f"{u.scheme}://{host}" + (f":{u.port}" if u.port else "")
    return host, origin


def _approve_remote(data):
    """R100-1b: /api/approval/remote（relay_agent が apv- の封筒をそのまま回す）。(ok, msg, extra)。"""
    env = data.get("envelope")
    if not isinstance(env, dict):
        return False, "envelope required", {}

    def write_reply(session, ask_id, extra):
        write_approval_reply(session, "allow", "", src="remote", ask_id=ask_id, extra=extra)

    state, reason, info = office_approve.approve(
        env, devices=load_devices(), verify=verify_envelope, rp=_relay_rp(), read_ask=_ask_raw,
        write_reply=write_reply, project_of=_ask_project, home=str(_HOME), available=dialog_seal.AVAILABLE,
        notify=_notify_security)
    rid = info.get("reqId") or ""
    if rid and office_actions.REQID_RE.match(rid) and reason not in ("replay", "bad-sig"):
        label = L_now(f"{info.get('tool') or '操作'} の許可", f"Allow {info.get('tool') or 'action'}")
        # R114: 方式（sig＝Face ID／tap＝ON の間のタップ）も控える（office_actions の監査に残る・公開ビューには載らない）
        office_actions.register_result(rid, "approve", label, state, output=reason, device=info.get("device", ""),
                                       mode=info.get("mode", ""))
    return True, state, {"state": state, "reason": reason, "mode": info.get("mode", "")}


def _approve_remote_set(data):
    """R103-1: /api/approval/remote_set（relay_agent が rst- の封筒をそのまま回す）。スマホから ON/OFF（本人裁定 2026-10-02）。"""
    env = data.get("envelope")
    if not isinstance(env, dict):
        return False, "envelope required", {}
    state, reason, info = office_approve.remote_set(env, devices=load_devices(), verify=verify_envelope,
                                                    rp=_relay_rp(), notify=_notify_security)
    rid = info.get("reqId") or ""
    if rid and office_actions.REQID_RE.match(rid) and reason not in ("replay", "bad-sig"):
        label = (L_now("スマホから許可を ON", "Phone approvals on") if info.get("on")
                 else L_now("スマホから許可を OFF", "Phone approvals off"))
        office_actions.register_result(rid, "remote_set", label, state, output=reason or str(info.get("until") or ""),
                                       device=info.get("device", ""))
    return True, state, {"state": state, "reason": reason, "until": info.get("until", 0)}


def _approve_enroll(data):
    """R100-1b: /api/approve/enroll（relay_agent が enr- の封筒をそのまま回す）。R103-1 から Mac の確認は無い（即時有効・通知と監査だけ）。"""
    env = data.get("envelope")
    if not isinstance(env, dict):
        return False, "envelope required", {}
    # R103-1: Mac の確認ダイアログは出さない（本人裁定 2026-10-02「登録も ON もスマホだけで完結」）。通知と監査だけ
    state, reason, fp = office_approve.enroll(
        env, devices=load_devices(), verify=verify_envelope, rp=_relay_rp(), confirm=None,
        notify=_notify_security)
    sess = str(env.get("session") or "")
    ticket = sess[4:] if sess.startswith("enr-") else ""
    if ticket and office_actions.REQID_RE.match(ticket) and reason not in ("replay", "bad-sig"):
        office_actions.register_result(ticket, "enroll", L_now("許可鍵の登録", "Approval key"), state,
                                       output=reason or fp)
    return True, state, {"state": state, "reason": reason}


def approve_status():
    """デスクトップの 📱 スマホ連携（loopback だけ）: ON の期限・端末ごとの許可鍵・今日の件数・中継の設定。"""
    devs = load_devices()
    return {"until": office_approve.remote_until(), "always": office_approve.REMOTE_ALWAYS,
            "keys": office_approve.keys_local(devs), "today": office_approve.today_summary(),
            # b4-mac: 登録の段階（受付の期限・Mac の確認待ち・直近の結果）＝Mac のモーダルが結果を知らせる
            "enroll": office_approve.enroll_local(), "enrollTries": office_approve.ENROLL_TRIES,
            "confirmWait": office_approve.ENROLL_CONFIRM_WAIT,
            "relay": bool(_relay_rp()), "available": bool(dialog_seal.AVAILABLE)}


PROJECT_ARCHES = frozenset(("phones", "cap", "beret", "pencil", "bowtie",
                           "mortar", "headset", "hardhat", "eyeshade"))
# R91: 殻の色（アクセサリと直交する「もう一段細かい」個体差）。
# 名前だけを持ち、実際の色は ui/core/archetype.js の SHELL_COLORS が正本
#（サーバーは配色を知らない＝見た目の正本は docs/art-direction.md 側に残す）。
PROJECT_COLORS = frozenset(("cream", "oak", "sage", "clay", "slate", "sand", "moss", "rose"))
# 個体（セッション）単位の見た目を持つ office_config.json の枠。上限を超えたら古い順に捨てる
#（設定ファイルが無限に太らない＝セッションIDは使い捨てなので放置すると溜まる一方）。
AVATAR_STYLE_MAX = 200


def _validated_style(fields):
    """{"arch":…, "color":…} のうち、送られてきたキーだけを検証して返す。"""
    out = {}
    if "arch" in fields:
        arch = fields["arch"]
        if arch is not None and (not isinstance(arch, str) or arch not in PROJECT_ARCHES):
            return None, "invalid accessory"
        out["arch"] = arch
    if "color" in fields:
        color = fields["color"]
        if color is not None and (not isinstance(color, str) or color not in PROJECT_COLORS):
            return None, "invalid color"
        out["color"] = color
    if not out:
        return None, "nothing to save"
    return out, ""


def set_avatar_style(avatar_id, scope, fields):
    """アバターの見た目を保存する。

    R91: 従来は cwd（プロジェクト）にしか保存できず、avatarMode=session（実既定）では
    「1体に付けたら同じフォルダの全員が同じ帽子になる」＝本人指摘の「統一で全部変わる」。
    scope="session" は roster の projectId（= sha1(cwd + "\n" + session)）で個体に保存する。
    """
    if not isinstance(avatar_id, str) or not re.fullmatch(r"[0-9a-f]{12}", avatar_id):
        return False, "invalid avatarId"
    if scope not in ("session", "project"):
        return False, "invalid scope"
    style, err = _validated_style(fields if isinstance(fields, dict) else {})
    if style is None:
        return False, err
    roster = office_json().get("roster", [])       # ★_lock の外で1回（office_json は同じ Lock を取る）
    entry = next((p for p in roster
                  if p.get("projectId") == avatar_id and not p.get("external")), None)
    if scope == "project":
        cwd = (entry or {}).get("cwd", "")
        if not cwd:
            cwd = next((p.get("cwd") for p in projects_index.projects_json().get("projects", [])
                        if p.get("cwd") and project_id_for(p["cwd"]) == avatar_id), "")
        if not cwd:
            return False, "unknown project"
    elif entry is None:
        # 出勤していない個体には保存しない（消えたセッションのゴミが config に溜まる）
        return False, "unknown avatar"
    with _lock, _file_flock(config_file()):
        cf = config_file()
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
            if not isinstance(cfg, dict) or not isinstance(cfg.get("projects", {}), dict):
                return False, "invalid office_config.json"
            if scope == "project":
                projects = cfg.setdefault("projects", {})
                key = project_config_key(cwd, cfg) or project_pattern(cwd)
                meta = projects.get(key, {})
                if not isinstance(meta, dict):
                    return False, "invalid project config"
                if key in projects:
                    projects[key] = {**meta, **style}
                else:
                    cfg["projects"] = {key: dict(style), **projects}
                # 個体側の上書きが残っていると「フォルダ全員」を選んでも変わらなく見える。
                # ★roster（いま出勤している人）で消すと足りない＝鮮度の窓から外れて
                # 一時的に非表示の個体が、再稼働したときに古い帽子を蘇らせる。
                # だから保存時に控えた key（フォルダ）で消す。
                avatars = cfg.get("avatars")
                if isinstance(avatars, dict):
                    for pid, meta in list(avatars.items()):
                        if isinstance(meta, dict) and meta.get("cwd") == cwd:
                            avatars.pop(pid, None)
            else:
                avatars = cfg.setdefault("avatars", {})
                if not isinstance(avatars, dict):
                    return False, "invalid avatars config"
                prev = avatars.get(avatar_id)
                # cwd=どのフォルダの個体か（「フォルダ全員」で確実に上書きを解除するため）。
                # ★設定パターン（project_config_key）ではなく実フォルダを控える＝
                # 後から add_project でそのフォルダを個別登録するとパターンが変わり、
                # パターンで突き合わせると解除できなくなる（Astra レビュー指摘）。
                avatars[avatar_id] = {**(prev if isinstance(prev, dict) else {}),
                                      **style, "cwd": entry.get("cwd", ""),
                                      "at": int(time.time())}
                if len(avatars) > AVATAR_STYLE_MAX:
                    def saved_at(item):
                        """手編集で at が null/文字列でも剪定が落ちないようにする。"""
                        v = item[1].get("at") if isinstance(item[1], dict) else 0
                        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
                    stale = sorted(avatars.items(), key=saved_at)
                    for old_id, _ in stale[:len(avatars) - AVATAR_STYLE_MAX]:
                        avatars.pop(old_id, None)
            _write_config(cfg)
            _mark_written()
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False, "could not save office_config.json"
    return True, "saved"


def set_project_arch(project_id, arch):
    """Back-compat wrapper: the folder-wide accessory (pre-R91 API)."""
    return set_avatar_style(project_id, "project", {"arch": arch})

def add_project(path, name, role, launch=False):
    """office_config.json へ登録し、必要なら Terminal で claude を起動する"""
    if not isinstance(path, str) or not path.strip():
        return False, "フォルダが存在しません", {}
    try:
        p = Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False, "パスが不正です", {}
    if not p.is_dir():
        return False, "フォルダが存在しません", {}
    # ホーム自体や親フォルダは cwd 部分マッチで全社員を乗っ取るので拒否
    home = Path.home().resolve()
    if p == home or p in home.parents:
        return False, "フォルダが広すぎます（ホームや親フォルダは登録できません）", {}
    name = short(str(name) if name else p.name, 30)
    role = short(str(role) if role else "", 30)
    if not name:
        return False, "名前が空です", {}
    pattern = project_pattern(str(p))
    cf = config_file()
    # read-modify-write を _lock+flock 内で原子的に（P4の daemon/dev 併走プロセスとの lost update 防止）
    with _lock, _file_flock(config_file()):
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
        except (OSError, json.JSONDecodeError):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）", {}
        projects = cfg.get("projects", {})
        existing = pattern in projects
        if existing:
            entry = dict(projects[pattern])
            entry["name"] = name
            if role:
                entry["role"] = role
            projects[pattern] = entry
            cfg["projects"] = projects
        else:
            entry = {"name": name, "role": role}
            # 先頭に挿入＝広いパターン(例: Downloads/works)より先にマッチさせる
            cfg["projects"] = {pattern: entry, **projects}
        _write_config(cfg)
        _mark_written()
    launched = launch_claude(str(p)) if launch else False
    return True, "登録しました", {
        "pattern": pattern, "existing": existing, "name": name, "launched": launched,
    }


# ---- 📱 スマホ連携（P3: ペアリング＋HMAC署名） ---------------------------
# 脅威モデル: 中継Worker の共有Bearer は「輸送」専用（DO到達資格）で指示を認可しない。
# 指示の真正性は relay_agent が Mac 上で per-device HMAC-SHA256 を検証して担保する。
# デバイス秘密 S(256bit) はここでローカル生成し ~/.claude/office_devices.json(600) と
# スマホの localStorage にしか存在しない（QR/リンクの光路以外でネットを流れない）。
# ゆえに Bearer が漏れても S が無い限り compare_digest を通る sig を作れず＝指示は偽造不可。
_SIG_LABEL = "aioffice-instruct"     # ドメイン分離ラベル（他用途のHMACと衝突させない）
_SIG_V = 1                           # 署名プロトコルのバージョン
DEVICE_TTL = 30 * 86400              # デバイス有効期限（30日）
# R116-S1b つながりの延長（本人裁定 2026-10-26・計画 ~/.claude/plans/r116-s1b-pair-extend.md）: Mac の［延長］は REKEY_WINDOW の間だけ
# 「作り直してよい」を出す。スマホが今の秘密で求めたら、新しい秘密（next）を今の秘密で封じて渡す＝新しい秘密は URL に一度も載らない。
# スマホが next で署名した受領（ack）を返したら昇格し、古い秘密（prev）は取りこぼし防止に PREV_GRACE だけ受ける。台帳の書き手は daemon だけ。
REKEY_WINDOW = 24 * 3600
PREV_GRACE = 600
REKEY_TARGET = "pair-rekey"          # 延長の封書の AAD の対象（スマホも同じ文字列で開く）


# R100-1b 後（本人「オンにしても何時までかが出ない」）: 端末の台帳は専用の鍵で守る。全体の _lock は office_json の組み立て
# （transcript の読み・外部の費用 API）が握り続けるので、📱 スマホ連携の一覧（prune_devices）が 7〜12 秒待たされていた。
_devices_lock = threading.RLock()


def load_devices():
    try:
        d = json.loads(DEVICES_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("devices"), dict):
            return d
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": 1, "devices": {}}


def save_devices(d):
    """台帳を atomic 保存。secret 平文のため tmp を **書き込み前に 0600 で作る**
    （デフォルトumaskで一瞬 0644 になる窓・.tmp 残置の world-readable を無くす）。"""
    DEVICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DEVICES_FILE.with_name(DEVICES_FILE.name + ".tmp")
    body = json.dumps(d, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
    tmp.replace(DEVICES_FILE)   # replace は tmp の 0600 を引き継ぐ（最終ファイルに 0644 窓ができない）


def new_device(label):
    """新しいスマホ端末を発行（device_id＋256bit秘密＋30日TTL）。台帳へ atomic 追記。"""
    label = short(str(label) if label else "スマホ", 40)
    now = int(time.time())
    device_id = "d_" + secrets.token_hex(6)          # d_ + 12 hex
    secret = secrets.token_hex(32)                   # 64 hex = 256bit
    with _devices_lock:
        d = load_devices()
        d.setdefault("devices", {})[device_id] = {
            "secret": secret, "label": label, "created": now,
            "expires": now + DEVICE_TTL, "revoked": False, "last_used": 0,
        }
        save_devices(d)
    return {"device_id": device_id, "secret": secret,
            "label": label, "created": now, "expires": now + DEVICE_TTL}


def revoke_device(device_id):
    with _devices_lock:
        d = load_devices()
        rec = d.get("devices", {}).get(device_id)
        if not rec:
            return False
        rec["revoked"] = True
        rec["revoked_at"] = int(time.time())
        for slot in ("next", "prev", "rekey_until"):   # R116-S1b: 延長の受け渡し中の秘密も一緒に捨てる
            rec.pop(slot, None)
        save_devices(d)
    office_approve.revoke_key(device_id)             # R100-1b: 端末を失効させたら許可鍵も
    return True


def _next_expires(rec):
    """R116-S1b: 受け渡し中の新しい秘密の期限（無い・壊れていれば 0）。"""
    nxt = rec.get("next") if isinstance(rec, dict) else None
    try:
        return int(nxt.get("expires") or 0) if isinstance(nxt, dict) else 0
    except (TypeError, ValueError):
        return 0


def _primary_live(rec, now):
    """R116-S1b: 今の秘密が使えるか（失効でない・期限内・秘密の形が正しい）。延長の求めを封じるのはこれが真のときだけ。"""
    if not isinstance(rec, dict) or rec.get("revoked"):
        return False
    try:
        bytes.fromhex(rec["secret"])
        return now <= int(rec.get("expires", 0))
    except (KeyError, TypeError, ValueError):
        return False


def _device_live(rec, now):
    """R116-S1b: 延長できる（＝まだ指示を送れる）端末か。今の秘密が期限内か、受け渡し中の新しい秘密（next）が生きている
    （別モデルレビュー 2 巡目 medium: 受領が届かないまま元の期限を過ぎても、next の署名は受ける＝一覧は有効のまま・延長と失効を押せる）。"""
    if _primary_live(rec, now):
        return True
    return (isinstance(rec, dict) and not rec.get("revoked")
            and _only_next({"devices": {"x": rec}}, "x", now) is not None)


def rekey_allow(device_id, now=None):
    """R116-S1b: Mac の［延長］。その端末に REKEY_WINDOW の間だけ「作り直してよい」を出す（秘密はまだ作らない）。
    (ok, msg, until)。失効・期限切れ・不明の端末は延ばせない。呼び手（/api/pair/extend）が物理確認・通知・監査をする。"""
    now = int(now or time.time())
    with _devices_lock:
        d = load_devices()
        rec = d.get("devices", {}).get(device_id) if isinstance(device_id, str) else None
        if not _device_live(rec, now):
            return False, L_now("延長できない端末です（失効・期限切れ・見つからない）",
                                "This phone can't be extended (revoked, expired or unknown)"), 0
        rec["rekey_until"] = now + REKEY_WINDOW
        save_devices(d)
    return True, L_now("延長を受け付けました（スマホでアプリを開くと完了します）",
                       "Extension armed — open the app on the phone to finish"), now + REKEY_WINDOW


def rekey_pending(devices=None, now=None):
    """R116-S1b: office_json.actions.approve.rk（中継へ出る）＝延長の窓が開いている端末 id（秘密ではない・上限 8）。"""
    now = int(now or time.time())
    devs = (devices if devices is not None else load_devices()).get("devices", {})
    out = []
    for did, rec in devs.items():
        try:
            if _device_live(rec, now) and int(rec.get("rekey_until") or 0) > now:
                out.append(did)
        except (TypeError, ValueError):
            continue
    return sorted(out)[:8]


def _only_next(devices, device_id, now):
    """R116-S1b: next の秘密だけを持つ台帳の写し（受領が next で署名されたか＝新しい秘密を持っている証明か、を確かめる）。"""
    rec = devices.get("devices", {}).get(device_id)
    nxt = rec.get("next") if isinstance(rec, dict) else None
    if not isinstance(nxt, dict) or rec.get("revoked"):
        return None
    try:
        exp = int(nxt.get("expires", 0))
        bytes.fromhex(nxt["secret"])
    except (KeyError, TypeError, ValueError):
        return None
    if now > exp:
        return None
    return {"devices": {device_id: {"secret": nxt["secret"], "expires": exp, "revoked": False}}}


def _pair_rekey(data, now=None):
    """R116-S1b: /api/pair/rekey（relay_agent が rky- の封筒をそのまま回す）。封筒は**ここで**確かめ直す（relay_agent を信じない）。
    step "req": 今の秘密で署名された求め＋延長の窓が開いている → next を作る（あれば同じものを使う＝冪等）→ 今の秘密で封じて置く。
    step "ack": next で署名された受領だけが昇格させる（今の秘密の ack は新しい秘密を持つ証明にならない）。(ok, msg, extra)。"""
    now = int(now or time.time())
    env = data.get("envelope") if isinstance(data, dict) else None
    devices = load_devices()
    ok, _reason, sess, text = verify_envelope(env, devices, now, 300)
    if not ok or not re.fullmatch(r"rky-[0-9a-f]{32}", sess):
        return False, "bad envelope", {"state": "denied"}
    device = env["device_id"]
    try:
        act = json.loads(text)
    except ValueError:
        act = None
    req_id = sess[4:]
    if (not isinstance(act, dict) or act.get("aioffice") != 1 or act.get("kind") != "rekey"
            or act.get("reqId") != req_id or act.get("step") not in ("req", "ack")):
        return False, "bad rekey", {"state": "denied"}
    if act["step"] == "ack":
        return _rekey_done(env, device, req_id, now)
    # 別モデルレビュー high 2: 新しい秘密（next）で署名された求め＝スマホはもう新しい秘密を持っている（受領が届かなかった）＝受領と同じく昇格
    nview = _only_next(devices, device, now)
    if nview is not None and verify_envelope(env, nview, now, 300)[0]:
        return _rekey_done(env, device, req_id, now)
    # step "req": 今の秘密（primary）で署名され、窓が開いているときだけ封じる
    with _devices_lock:
        d = load_devices()
        rec = d.get("devices", {}).get(device)
        primary = {"devices": {device: {"secret": rec.get("secret"), "expires": rec.get("expires"), "revoked": False}}} \
            if _primary_live(rec, now) else None
        if primary is None or not verify_envelope(env, primary, now, 300)[0]:
            return False, "not current", {"state": "denied"}
        try:
            window = int(rec.get("rekey_until") or 0)
        except (TypeError, ValueError):
            window = 0
        if window <= now:
            return False, "not armed", {"state": "denied"}
        nxt = rec.get("next")
        if _only_next(d, device, now) is None or not re.fullmatch(r"[0-9a-f]{64}", str(nxt.get("secret"))):
            # 無い・切れた・壊れた next は作り直す（有効な next は取り直しても同じものを渡す＝届いた方と食い違わない）
            nxt = {"secret": secrets.token_hex(32), "expires": now + DEVICE_TTL, "created": now}
            rec["next"] = nxt
            save_devices(d)
        secret, payload = rec["secret"], {"s": nxt["secret"], "e": int(nxt["expires"])}
    # 別モデルレビュー high 1: 許可鍵の期限は求めの時点（鍵がまだ有効なうち）で新しい期限へ。受領が元の期限の後に届くと、昇格の時点では
    # 鍵が切れていて延ばせず、approver が範囲つきの許可を全プロジェクトへ広げた。端末が昇格しなければ _device_ok が鍵ごと止める
    office_approve.extend_key(device, payload["e"], now)
    if not dialog_seal.AVAILABLE:
        return False, "unavailable", {"state": "unavailable"}
    bundle = dialog_seal.seal(secret, device, req_id, REKEY_TARGET, payload, iat=now)
    dialog_seal.store_bundle(req_id, bundle, replace_key=f"rekey:{device}", urgent=True)
    office_actions._audit({"kind": "rekey", "reqId": req_id, "device": device, "ts": now, "state": "sealed"})
    return True, "sealed", {"state": "sealed"}


def _rekey_done(env, device, req_id, now):
    """R116-S1b: 受領（ack）と、新しい秘密で署名された求めの受け口。Mac が「済み」をスマホの今の秘密で封じて返す
    （別モデルレビュー 3 巡目: スマホは状態や時刻から完了を推さず、この封書を開けたときだけ受領待ちを終える）。
    - next で署名されている → next を今の秘密へ昇格（古い秘密は PREV_GRACE だけ受ける・許可鍵の期限も追う・通知と監査）→「済み」を新しい秘密で
    - 今の秘密で署名され、受け渡し中の秘密が無い → もう昇格済み（スマホが「済み」を受け取り損ねた）→「済み」だけ返す（台帳は替えない）
    - それ以外（受け渡し中なのに今の秘密の受領＝新しい秘密を持つ証明にならない・失効・知らない鍵）→ 何もしない
    確かめ直しは台帳の鍵の中で（確かめた後に台帳が替わる隙を作らない）。"""
    promoted = False
    with _devices_lock:
        d = load_devices()
        rec = d.get("devices", {}).get(device)
        view = _only_next(d, device, now)
        if view is not None and verify_envelope(env, view, now, 300)[0]:
            nxt = rec["next"]
            old_secret, old_exp = rec.get("secret"), int(rec.get("expires") or 0)
            rec["secret"], rec["expires"] = nxt["secret"], int(nxt["expires"])
            rec["prev"] = {"secret": old_secret, "until": min(now + PREV_GRACE, max(old_exp, now))}
            rec["extended_at"] = now
            for slot in ("next", "rekey_until"):
                rec.pop(slot, None)
            save_devices(d)
            promoted = True
        elif not (view is None and _primary_live(rec, now) and verify_envelope(
                env, {"devices": {device: {"secret": rec["secret"], "expires": rec["expires"], "revoked": False}}}, now, 300)[0]):
            return True, "noop", {"state": "noop"}
        secret, new_exp, label = rec["secret"], int(rec["expires"]), rec.get("label", "")
        try:
            armed = 1 if int(rec.get("rekey_until") or 0) > now else 0   # 新しい窓（もう一度［延長］）＝スマホはすぐ求めてよい
        except (TypeError, ValueError):
            armed = 0
    if dialog_seal.AVAILABLE:
        dialog_seal.store_bundle(req_id, dialog_seal.seal(secret, device, req_id, REKEY_TARGET,
                                                          {"done": 1, "e": new_exp, "rk": armed}, iat=now),
                                 replace_key=f"rekey:{device}", urgent=True)
    if not promoted:
        return True, "done", {"state": "done"}
    office_approve.extend_key(device, new_exp, now)
    office_actions._audit({"kind": "rekey", "device": device, "ts": now, "state": "extended", "expires": new_exp})
    with _lock:
        _mark_written()
    md = time.strftime("%m/%d", time.localtime(new_exp)).lstrip("0").replace("/0", "/")
    _notify_security(L_now(f"📱 スマホのつながりを延長しました（{md} まで）", f"📱 Phone pairing extended (until {md})"),
                     label or device)
    return True, "extended", {"state": "extended", "expires": new_exp}


DEVICE_KEEP_DEAD = 7 * 86400      # 期限切れを台帳に残す期間
DEVICE_KEEP_REVOKED = 3600        # 失効直後は「失効済み」として残す（押した結果が見えるように）


def prune_devices(now=None):
    """失効・期限切れの端末を台帳から落とす（秘密を必要以上に持ち続けない）。

    実測（2026-08-28）: 📱スマホ連携を押すたびに新しい鍵が増え、**57件（うち有効29件）**
    まで溜まっていた。どれも署名付き指示を送れる鍵なので、使い終わったものは消す。
    有効なものには一切触らない（消すのは revoked と、期限切れから DEVICE_KEEP_DEAD 経過）。
    """
    now = int(now or time.time())
    with _devices_lock:
        d = load_devices()
        devs = d.get("devices", {})
        dead = []
        tidied = False
        for did, rec in devs.items():
            exp = int(rec.get("expires") or 0)
            if rec.get("revoked"):
                # 押した直後は一覧に「失効済み」として残す（操作の結果が見えないと不安）。
                # revoked_at を持たない旧レコードは即対象（もう使えないので残す意味がない）。
                if now - int(rec.get("revoked_at") or 0) > DEVICE_KEEP_REVOKED:
                    dead.append(did)
            elif exp and max(exp, _next_expires(rec)) + DEVICE_KEEP_DEAD < now:
                # R116-S1b（別モデルレビュー medium）: 新しい秘密（next）が生きている間は、元の期限から 7 日を過ぎても端末ごと消さない
                #（受領を送れないまま長くオフラインだったスマホが戻ったとき unknown-device にしない）
                dead.append(did)
            # R116-S1b: 切れた延長の窓・受け渡し中の秘密・猶予の切れた古い秘密は項目ごと捨てる（壊れた形も捨てる）
            for slot, lim in (("rekey_until", None), ("next", "expires"), ("prev", "until")):
                if slot not in rec:
                    continue
                v = rec[slot]
                try:
                    stale = int(v if lim is None else v.get(lim, 0)) < now
                except (AttributeError, TypeError, ValueError):
                    stale = True
                if stale:
                    rec.pop(slot, None)
                    tidied = True
        for did in dead:
            devs.pop(did, None)
        if dead or tidied:
            save_devices(d)
    return len(dead)


def list_devices():
    """secret を伏せたデバイス一覧（画面表示用）。状態を明示し、有効なものを先に出す。"""
    prune_devices()
    now = int(time.time())
    d = load_devices()
    seen = load_device_seen()
    out = []
    for did, rec in d.get("devices", {}).items():
        expires = int(rec.get("expires") or 0)
        last = rec.get("last_used", 0)
        last = max(last if isinstance(last, (int, float)) and not isinstance(last, bool) else 0, seen.get(did, 0))
        # R116-S1b（別モデルレビュー 2 巡目 medium）: 受け渡し中の新しい秘密（next）が生きていれば、元の期限を過ぎても有効
        # （その秘密で指示を送れる＝画面から失効できないと困る）。残り日数は長い方の期限で数える
        expires = max(expires, _next_expires(rec)) if _only_next({"devices": {"x": rec}}, "x", now) else expires
        state = ("revoked" if rec.get("revoked")
                 else "expired" if expires and expires <= now else "active")
        # R116-S1b: 延長の進み具合（wait＝［延長］を押した・スマホがまだ求めていない／pending＝新しい秘密を渡した・受領待ち）
        rekey = ""
        if state == "active":
            try:
                armed = int(rec.get("rekey_until") or 0) > now
            except (TypeError, ValueError):
                armed = False
            rekey = "pending" if isinstance(rec.get("next"), dict) else "wait" if armed else ""
        out.append({
            "device_id": did, "label": rec.get("label", ""),
            "created": rec.get("created", 0), "expires": expires,
            "revoked": bool(rec.get("revoked")), "last_used": int(last),
            # 「どれが今も使える鍵か」が画面から分かること（29件全部が同じ「スマホ」表示で
            # 見分けられない状態だった）。日数は表示側の計算をサーバーに寄せる。
            "state": state, "daysLeft": max(0, (expires - now) // 86400) if expires else 0,
            "rekey": rekey,
        })
    out.sort(key=lambda x: (x["state"] != "active", -x["created"]))
    return out


DEVICE_SEEN_MAX = 200             # 「最後に使った時刻」を持つ端末の上限（古い順に捨てる＝ファイルが太り続けない）
_DEVICE_ID_RE = re.compile(r"d_[0-9a-f]{12}")


def load_device_seen():
    """{device_id: 最後に署名を検証できた epoch 秒}。読めない・壊れている値は捨てる（一覧の飾りなので失敗は黙る）。"""
    try:
        d = json.loads(DEVICES_SEEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: int(v) for k, v in d.items()
            if isinstance(k, str) and _DEVICE_ID_RE.fullmatch(k)
            and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0}


def mark_device_used(device_id, now=None):
    """端末の署名を検証できた時刻を控える（relay_agent が配達の前に呼ぶ・間引きは呼び手）。
    秘密は書かない・0600・flock で daemon の読みと relay_agent の書きを直列化する。"""
    if not isinstance(device_id, str) or not _DEVICE_ID_RE.fullmatch(device_id):
        return False
    now = int(now or time.time())
    DEVICES_SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    with _file_flock(DEVICES_SEEN_FILE):
        d = load_device_seen()
        d[device_id] = max(now, d.get(device_id, 0))
        if len(d) > DEVICE_SEEN_MAX:
            d = dict(sorted(d.items(), key=lambda kv: kv[1])[-DEVICE_SEEN_MAX:])
        office_common.atomic_write_json(DEVICES_SEEN_FILE, d, mode=0o600)
    return True


def relay_config():
    """~/.claude/office_relay.json から中継URL＋輸送トークンを読む（無ければ空）。"""
    p = _HOME / ".claude" / "office_relay.json"
    try:
        c = json.loads(p.read_text(encoding="utf-8"))
        return (c.get("url") or "").rstrip("/"), c.get("token") or ""
    except (OSError, json.JSONDecodeError):
        return "", ""


def pair_url(device):
    """QR/リンクに載せる /app ディープリンク。中継未設定なら空文字（トークンはhex＝URL安全）。"""
    url, token = relay_config()
    if not url or not token:
        return ""
    return (f"{url}/app#v={_SIG_V}&d={device['device_id']}"
            f"&s={device['secret']}&t={token}&e={device['expires']}")


def pair_qr_svg(pu):
    """pair_url を QR SVG に（tools/qr_gen.py=vendored segno を subprocess・payloadはstdinで渡す＝
    ps に secret を晒さない）。office_server の stdlib純度を保つため import せず subprocess。失敗時は空文字。"""
    if not pu:
        return ""
    try:
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "qr_gen.py")],
                           input=pu, capture_output=True, text=True, timeout=15)
        if r.returncode == 0 and r.stdout.startswith("<svg"):
            return r.stdout
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _canonical(device_id, session, text, ts, nonce):
    """署名対象の正準バイト列。textは生UTF-8のsha256hexに畳む（可変長の区切り注入を封じ、
    NFC正規化しない＝JS TextEncoder と Python encode('utf-8') が同一バイト）。"""
    th = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return "\n".join([_SIG_LABEL, f"v{_SIG_V}", device_id, session,
                      str(ts), nonce, th]).encode("utf-8")


def sign_envelope(secret_hex, device_id, session, text, ts, nonce, v=_SIG_V):
    """署名封筒を生成（テスト/relay_e2e/スマホJS と同一計算の正本）。"""
    sig = hmac.new(bytes.fromhex(secret_hex),
                   _canonical(device_id, session, text, ts, nonce),
                   hashlib.sha256).hexdigest()
    return {"v": v, "device_id": device_id, "session": session, "text": text,
            "ts": ts, "nonce": nonce, "alg": "HS256", "sig": sig}


def verify_envelope(env, devices, now, window):
    """署名封筒を検証する純関数（nonce/rate は触らない＝relay_agent の責務）。
    戻り値 (ok, reason, session, text)。ok=False の reason は棄却理由（ログ/テスト用）。"""
    if not isinstance(env, dict):
        return False, "bad-envelope", "", ""
    if env.get("v") != _SIG_V:
        return False, "bad-version", "", ""
    if env.get("alg") != "HS256":
        return False, "bad-alg", "", ""
    # 非文字列フィールドは空扱い（re.fullmatch に非strを渡すと TypeError で落ちる＝1封筒で常駐死）
    d_id = env.get("device_id") if isinstance(env.get("device_id"), str) else ""
    sess = env.get("session") if isinstance(env.get("session"), str) else ""
    nonce = env.get("nonce") if isinstance(env.get("nonce"), str) else ""
    sig = env.get("sig") if isinstance(env.get("sig"), str) else ""
    ts = env.get("ts")
    text = env.get("text", "")
    # canonical 構築の前に形式検証（\n非包含を保証＝区切り注入の封じ）
    if not re.fullmatch(r"d_[0-9a-f]{12}", d_id):
        return False, "bad-device-id", "", ""
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", sess):
        return False, "bad-session", "", ""
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return False, "bad-nonce", "", ""
    if not re.fullmatch(r"[0-9a-f]{64}", sig):
        return False, "bad-sig-fmt", "", ""
    if not isinstance(ts, int) or isinstance(ts, bool):
        return False, "bad-ts", "", ""
    if not isinstance(text, str) or not text or len(text) > 4000:
        return False, "bad-text", "", ""
    rec = devices.get("devices", {}).get(d_id)
    if not isinstance(rec, dict):
        return False, "unknown-device", "", ""
    if rec.get("revoked"):
        return False, "revoked", "", ""
    # 台帳レコードが手編集/移行不整合で壊れていても純関数契約を守る（例外を出さず理由を返す＝
    # 1レコードの不正が relay_agent の配達バッチ全体を巻き込まない）
    try:
        expires = int(rec.get("expires", 0))
    except (TypeError, ValueError):
        return False, "bad-record", "", ""
    # R116-S1b: 延長の受け渡し中の新しい秘密（next・その期限まで）と、昇格の直後の古い秘密（prev・PREV_GRACE の間）も受ける。
    # 失効は上で全部止めている。壊れた next/prev は無いものとして扱う（今の秘密の検証を巻き込まない）。
    alts = []
    for slot, lim in (("next", "expires"), ("prev", "until")):
        alt = rec.get(slot)
        if isinstance(alt, dict):
            try:
                if now <= int(alt.get(lim, 0)):
                    alts.append(bytes.fromhex(alt["secret"]))
            except (KeyError, TypeError, ValueError):
                continue
    if now > expires and not alts:
        return False, "expired", "", ""
    if abs(now - ts) > window:
        return False, "stale-ts", "", ""
    keys = alts
    if now <= expires:
        try:
            keys = [bytes.fromhex(rec["secret"])] + alts
        except (KeyError, TypeError, ValueError):
            return False, "bad-record", "", ""
    canon = _canonical(d_id, sess, text, ts, nonce)
    for secret_key in keys:
        expect = hmac.new(secret_key, canon, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expect, sig):
            return True, "ok", sess, text
    return False, "bad-sig", "", ""


# 最小静的ページ（旧: ページ全文の複製を内蔵→ドリフト源のため2026-07-14に廃止。
# UIの正本は ui/boot.html＋ui/iso/**）
PAGE_FALLBACK = r"""<!doctype html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Office — UI読込エラー</title>
<style>
body{font-family:system-ui,sans-serif;max-width:42rem;margin:4rem auto;padding:0 1rem;line-height:1.7}
code{background:#f2f2f2;padding:.1rem .3rem}
</style>
</head>
<body>
<main>
<h1>ui/boot.html を読み込めませんでした</h1>
<p>対処:</p>
<ol>
<li>リポジトリの <code>ui/</code> ディレクトリが存在するか確認</li>
<li>常駐（P4）導入済みなら <code>bash macapp/install.sh</code> を再実行して <code>app/</code> を再デプロイ</li>
</ol>
<p>API (/api/office) は稼働しています</p>
</main>
</body>
</html>
"""


# DNSリバインディング/CSRF対策: 受け付けるHost/Originはループバックのみ
_LOOPBACK_HOST = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\]|::1)(:\d+)?$")
_LOOPBACK_ORIGIN = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$")
# R100-0: Origin 必須の POST（Handler._csrf_strict）。relay_agent が回す /api/dialog/sealed・/api/action/exec は
# 封筒の署名で守る別経路なのでここに入れない。
_STRICT_POST = ("/api/approval/reply", "/api/pair/new", "/api/pair/revoke",
                # R116-S1b: つながりの延長（中継から指示を出せる期間を延ばす＝画面の操作だけ・物理確認と通知）
                "/api/pair/extend",
                "/api/recipes/set", "/api/config/dialog_relay",
                # R100-1b: スマホから許可の ON・許可鍵の登録チケット・失効（画面の操作だけ）
                "/api/config/remote_approve", "/api/approve/enroll_ticket", "/api/approve/revoke",
                # R103-5: 接続テスト（鍵を相手へ送る＝画面の操作だけ）
                "/api/providers/test",
                # R128 #4: Bot パネル（Bot の登録・直し・削除・消音＝画面の操作だけ・DOOR_BOT_ROUTES と同じ 3 本＝test_door_panel がピン）
                "/api/door/bot/add", "/api/door/bot/remove", "/api/door/bot/mute",
                # R142-S1-0: 端末まわり（端末・のぞき窓・［ターミナルを前へ］・計器・R142 の設定の書き込み）は**接頭辞**で持つ
                # （路を 1 本ずつ並べない＝後から同じ接頭辞に足した路が黙って開かない）。今ある路は /api/term/{open,input,resize,close}
                # と /api/terminal/focus だけ（host・funnel・config/host_ は後の段が足す路の頭）。GET（/api/term/list・stream・streams）は
                # 今のまま。持ち分の表と網羅の検査= tests/test_strict_post.py（後の段は自分の行を足す）
                "/api/term/", "/api/host/", "/api/terminal/", "/api/funnel", "/api/config/host_",
                # R143-S1a-2: ボスの POST（数える口・設定）は全部 Origin 必須（前方一致 1 本・GET の brief は loopback＋CSRF）
                "/api/boss/")


# ── R143-S1a-2: ボス（office_boss）に渡す持ち物 ─────────────────────────────────────────
# 閉じた集合（office_boss.HOST_KEYS）。人の代わりに送る・許す・雇う・端末を開く・答える関数は入れない（門 G1 が AST で見る）。
# 名簿は数えるのに要る鍵だけを写して渡す（本文・パス・問いの文はボスに届かない）。docs/boss.md。
_BOSS_ROW_KEYS = ("session", "vendor", "state", "kind", "age", "approvalMin", "listening", "projectId", "title",
                  "disp", "name", "dept", "minionsLive")


def _boss_row(e, quiet=frozenset()):
    """名簿の 1 行の写し（ボスの数え用）: 表示名と状態と数だけ。問いは有無だけ・ask と err は種類と数だけ。
    R143-S1a-3: sid8＝会話の短い印（office_timeline.sid8＝sid の SHA-1 の先頭 8 桁・夜の控えに書くのはこれだけ）・
    rosterFinished＝名簿の側の返事待ち（office_timeline.roster_finished の 1 本＝定義し直さない）・quiet＝消音の Bot（朝の通知で数えない）。"""
    out = {k: e[k] for k in _BOSS_ROW_KEYS if isinstance(e.get(k), (str, int, float, bool))}
    attn = e.get("attention")
    out["attention"] = attn if isinstance(attn, bool) else bool(e.get("approvalMin") or e.get("question"))
    out["question"] = bool(e.get("question"))
    ask, err = e.get("ask"), e.get("err")
    if isinstance(ask, dict):
        out["ask"] = {k: ask[k] for k in ("tool", "kind", "min") if isinstance(ask.get(k), (str, int, float))}
    if isinstance(err, dict):
        out["err"] = {k: err[k] for k in ("k", "ago") if isinstance(err.get(k), (str, int, float))}
    out["sid8"] = office_timeline.sid8(e.get("session"))
    out["rosterFinished"] = bool(office_timeline.roster_finished(e))
    out["quiet"] = e.get("session") in quiet
    return out


def _boss_office():
    """名簿の写し（ボスの持ち物 office）: {roster, employees, res: {sevenDay, staleSec}}。本文の鍵は入れない。"""
    office = office_json()
    res = office.get("res") if isinstance(office.get("res"), dict) else {}
    quiet = _quiet_sessions(office.get("employees"))
    return {"roster": [_boss_row(r, quiet) for r in office.get("roster") or () if isinstance(r, dict)],
            "employees": [_boss_row(e, quiet) for e in office.get("employees") or () if isinstance(e, dict)],
            "res": {k: res[k] for k in ("sevenDay", "staleSec")
                    if isinstance(res.get(k), (int, float)) and not isinstance(res.get(k), bool)}}


def _boss_home():
    return _HOME


def _boss_config():
    """ボスの設定（office_config.json の boss の鍵の写し）。実際に開いて決める: ファイルが無い（FileNotFoundError）ときだけ {}・
    読めない（権限・親のフォルダに入れない・入出力）・壊れている（JSON として読めない・根が辞書でない・UTF-8 でない）ときは例外＝
    既定と区別する（R143-S2a: 「ボスに読ませない」の有無が分からない回は返事を読まない）。exists() で先に見ない（入れない親の
    フォルダでも False＝「無い」に化ける）。"""
    try:
        text = config_file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        config = json.loads(text)
    except ValueError as exc:
        raise ValueError("office_config.json broken") from exc
    if not isinstance(config, dict):
        raise ValueError("office_config.json is not an object")
    raw = config.get("boss")
    return copy.deepcopy(raw) if isinstance(raw, dict) else {}


def _boss_write_config(update):
    """office_config.json の boss の鍵だけを、ロックの中で update(今の boss の写し) の値に置き換える（ほかの鍵は触らない）。"""
    with _lock, _file_flock(config_file()):
        cf = config_file()
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("office_config.json unreadable") from exc
        if not isinstance(cfg, dict):
            raise ValueError("office_config.json unreadable")
        old = cfg.get("boss")
        new = update(copy.deepcopy(old) if isinstance(old, dict) else {})
        if not isinstance(new, dict):
            raise ValueError("bad boss config")
        cfg["boss"] = new
        _write_config(cfg)
    return copy.deepcopy(new)


def _boss_finished(now, employees):
    """返事待ちの人（正本= office_timeline.finished_json・読むだけ）。"""
    return office_timeline.finished_json(_HOME, now, employees=employees)


def _boss_codex_gauge(now):
    """Codex の枠（status_board の Codex の行＝rollout の末尾を読むだけ・外へ出ない）。"""
    return status_board.collect_codex(now)


def _boss_notify(title, body, quiet=False):
    """R143-S1a-3: ボスの朝の通知（件数だけの文・ローカルの通知だけ）。quiet＝音なし（notify_mac の 1 つの引数）。
    テスト／dev（OFFICE_HOME 注入）では偽の通知の行き先が無ければ鳴らさない（_notify_security と同じ掟）。"""
    if os.environ.get("OFFICE_HOME") and not os.environ.get("OFFICE_FAKE_NOTIFY"):
        return
    notify_mac(title, body, quiet=quiet)


def _boss_session_meta(what, now, arg):
    """R143-S1a-3: 会話の記録と時間軸の鍵と時刻だけ（本文を返さない・読むだけ）。"firstSpeech"＝日ごとの最初の人の発話（arg＝日数）／
    "replay"＝夜の控えの再現の数（arg＝{at, ids, employees}）。ほかの what は ValueError。"""
    if what == "firstSpeech":
        return office_timeline.first_speech(_HOME, now, arg)
    if what == "humanSince":                  # 朝の後の最初の人の発話（arg＝{since, after}・時刻だけ）
        return office_timeline.human_since(_HOME, now, arg["since"], arg.get("after"))
    if what == "replay":
        return office_timeline.night_replay(_HOME, now, arg["at"], arg["ids"], employees=arg.get("employees"))
    raise ValueError("unknown session meta")


def _boss_reply_tail(sid):
    """R143-S2a: 最後の返事（会話ファイルの末尾 256KB だけを読み、最後の assistant の text ブロック 1 つの全体・読むだけ＝
    コードの囲みはボスが全体で決めてから末尾 1,500 字の中の行だけを拾う）。AI なしの提案の回収の材料＝ボスは拾った行を
    手元の画面（GET /api/boss/report）に出すだけ（ファイルにも中継にも出さない）。
    正本= office_timeline.reply_tail（tools/boss_stats.py --proposals も同じ読み手）。"""
    return office_timeline.reply_tail(_HOME, sid)


def _boss_host():
    return {"now": time.time, "lang": office_lang, "home": _boss_home, "config": _boss_config,
            "write_boss_config": _boss_write_config, "office": _boss_office, "finished": _boss_finished,
            "codex_gauge": _boss_codex_gauge, "notify": _boss_notify, "session_meta": _boss_session_meta,
            "reply_tail": _boss_reply_tail}


_BOSS_LOCK = threading.Lock()
_BOSS_HOST = {}


def _boss():
    """持ち物を渡したボス（初めて使うときに 1 回だけ渡す・import の時には何もしない＝中継と MCP のプロセスでは渡さない）。"""
    with _BOSS_LOCK:
        if not _BOSS_HOST:
            _BOSS_HOST.update(_boss_host())
        if not office_boss.attached(_BOSS_HOST):
            office_boss.attach(_BOSS_HOST)
    return office_boss


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_sse_headers(self):
        # HTTP/1.0: Content-Length を付けず、切断までストリームを送る。
        # 読まないクライアントで送信バッファが満杯になると write が無期限に止まり、購読キューも溜まる
        # （Astra レビュー指摘）→ ソケットに書き込みタイムアウトを付け、timeout で unsubscribe へ落とす。
        try:
            self.connection.settimeout(SSE_WRITE_TIMEOUT)
        except (OSError, AttributeError):
            pass
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _events(self):
        if office_events is None or os.environ.get("OFFICE_EVENTS") == "0":
            return self._deny(503, "events unavailable")
        qs = parse_qs(self.path.partition("?")[2], keep_blank_values=True)
        raw_since = qs.get("since", [None])
        if (len(raw_since) != 1 or raw_since[0] is not None
                and not re.fullmatch(r"[0-9]{1,20}", raw_since[0])):
            return self._deny(400, "bad since")
        subscriber = office_events.subscribe()
        if subscriber is None:
            return self._deny(429, "too many event subscribers")

        def send(kind, data):
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write(f"event: {kind}\ndata: {body}\n\n".encode("utf-8"))
            self.wfile.flush()

        try:
            self._send_sse_headers()
            current = office_events.seq()
            # 再起動前の大きなカーソルでも、その後のライブ通知を捨てない。
            last = current if raw_since[0] is None else min(int(raw_since[0]), current)
            send("hello", {"seq": current, "v": 2})

            follow = None   # 反証 R115 #2: 走査し直しに間に合わずに先に送った poke の追いかけ（中身・走査の印・期限）

            def poke(event, live=False):
                nonlocal last, follow
                if event["seq"] > last:
                    marks = None
                    # R115-S1b: ライブの poke で続きが積まれていない（連続の最後）なら、失効した値の走査し直しを待ってから
                    # 知らせる（最大 POKE_FRESH_WAIT 秒）＝poke を受けた UI の取り直しが SWR の古い値を掴まない。
                    # 間に合わない（遅い・失敗）ときは先に送り、この後に走査が成功したら同じ poke をもう 1 回送る
                    if live and subscriber.empty() and not _wait_fresh(POKE_FRESH_WAIT):
                        marks = _scan_marks()
                    # hook の追加フィールドや本文は SSE に載せない。
                    data = {key: event[key] for key in ("seq", "ts", "ev", "sid")}
                    send("poke", data)
                    last = event["seq"]
                    if live:        # 次のライブの poke が前の追いかけを引き継ぐ（その poke が自分で走査し直しを待つ）
                        follow = None if marks is None else (data, marks, time.monotonic() + POKE_FOLLOW_WAIT)

            # 先に subscribe 済みなので、履歴取得との間のイベントもキューに残る。
            for event in office_events.recent(last, limit=office_events.RING):
                poke(event)
            while True:
                try:
                    event = subscriber.get(timeout=15 if follow is None else POKE_FOLLOW_TICK)
                except queue.Empty:
                    if follow is None:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    fresh = _fresh_since(follow[1])     # 走査は起こさない（再試行は次の GET）
                    if fresh:
                        send("poke", follow[0])         # UI は poke ごとに取り直す（seq で重複を捨てない）
                    if fresh is not None or time.monotonic() >= follow[2]:
                        follow = None
                    continue
                poke(event, live=True)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout, OSError):
            pass
        finally:
            office_events.unsubscribe(subscriber)

    def _loopback(self):
        return getattr(self, "client_address", ("",))[0] in ("127.0.0.1", "::1")

    def _term_stream(self):
        """R99: 端末 1 本の出力を SSE で流す。出力は**ここでしか外へ出ない**（保存も中継もしない）。
        EventSource はヘッダを付けられないので、UI は /api/events と同じく fetch＋getReader で読む。"""
        qs = parse_qs(self.path.partition("?")[2], keep_blank_values=True)
        tid = (qs.get("id") or [""])[0]
        if not re.fullmatch(r"[0-9a-f]{16}", tid or ""):
            return self._deny(400, "bad id")
        raw_from = (qs.get("from") or [""])[0]
        if raw_from and not re.fullmatch(r"[0-9]{1,15}", raw_from):
            return self._deny(400, "bad from")
        term = office_pty.get(tid)
        if term is None:
            return self._deny(404, "no such terminal")
        # from＝この視聴者が読み終えた通し番号。リングの中なら続きだけ（reset しない＝画面モードが残る）
        backlog, start, reset, prefix, viewer = term.subscribe(int(raw_from) if raw_from else None)

        def send(kind, payload):
            self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode("ascii"))
            self.wfile.flush()

        try:
            self._send_sse_headers()
            hello = {**term.public(), "from": start, "reset": reset}
            if prefix:
                hello["modes"] = office_pty.b64(prefix)   # 頭から流し直すときの画面モードの立て直し
            send("hello", json.dumps(hello, separators=(",", ":")))
            for i in range(0, len(backlog), 32768):
                send("out", office_pty.b64(backlog[i:i + 32768]))
            while not viewer.dropped:
                try:
                    # 3 秒ごとに ping＝切れた視聴者を早く見つけて枠を空ける（15 秒だと素早いタブ切替で
                    # 古い購読が枠を埋め、見ている画面の更新が止まった）
                    item = viewer.q.get(timeout=3)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break                            # 遅すぎて切られた＝UI が再接続して backlog から戻る
                if isinstance(item, tuple):
                    send("exit", json.dumps({"code": item[1]}))
                    break
                # 溜まっているぶんを 1 つにまとめて送る（全画面 TUI は細切れに大量に書く）
                chunk = bytearray(item)
                while len(chunk) < 65536:
                    try:
                        nxt = viewer.q.get_nowait()
                    except queue.Empty:
                        break
                    if not isinstance(nxt, (bytes, bytearray)):
                        viewer.q.put(nxt)            # exit / 切断の印は次の周で扱う
                        break
                    chunk += nxt
                send("out", office_pty.b64(bytes(chunk)))
        except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout, OSError):
            pass
        finally:
            term.unsubscribe(viewer)

    def _term_streams(self):
        """R111-B0: 複数の端末（最大 MAX_TERMS 本）の出力を **1 本の SSE** で流す（多重化）。
        なぜ多重化か: このサーバーは HTTP/1.0＝短い要求（/api/office・一覧・打鍵の POST・resize）も毎回 1 接続を
        食う。ブラウザの同一オリジンは 6 本まで＝4 ペインを 1 本ずつ購読すると /api/events と合わせて 5 本が
        塞がり、打鍵の POST が後ろで待つ。1 本に束ねれば長い接続はペイン数に依らず 2 本・スレッドも 1。

        契約（単一の /api/term/stream に id を足しただけ・出力はここでしか外へ出ない＝保存も中継もしない）:
          GET /api/term/streams?ids=<id>,<id>…&from=<id>:<n>,…（from は任意・ids に無い id の from は無視）
          event: hello  data: {…term.public()（id を含む）, "from": n, "reset": bool, "modes"?: b64}
          event: out    data: <id> <base64>          （JSON にしない＝id と空白 1 つ）
          event: exit   data: {"id": <id>, "code": int|null}   （未知の id は 404 にせずこれだけ・code null）
          : ping（3 秒）／全 id が exit したら閉じる／どれかの視聴者が切られたら接続ごと閉じる
          （クライアントは全 id の from で繋ぎ直す＝単一 stream の再接続と同じ意味）。"""
        qs = parse_qs(self.path.partition("?")[2], keep_blank_values=True)
        raw_ids = qs.get("ids") or [""]
        ids = raw_ids[0].split(",") if len(raw_ids) == 1 and raw_ids[0] else []
        if (not 1 <= len(ids) <= office_pty.MAX_TERMS or len(set(ids)) != len(ids)
                or not all(re.fullmatch(r"[0-9a-f]{16}", t) for t in ids)):
            return self._deny(400, "bad ids")
        raw_from = qs.get("from") or [""]
        if len(raw_from) != 1:
            return self._deny(400, "bad from")
        froms = {}
        for part in raw_from[0].split(",") if raw_from[0] else ():
            m = re.fullmatch(r"([0-9a-f]{16}):([0-9]{1,15})", part)
            if not m or m.group(1) in froms:
                return self._deny(400, "bad from")
            froms[m.group(1)] = int(m.group(2))
        # 共有キュー 1 本＝(tid, item) を端末をまたいで到着順に積む（端末ごとの順序は FIFO が守る）
        shared = queue.Queue(maxsize=office_pty.VIEWER_QUEUE * len(ids))
        subs = {}          # tid → (term, viewer, backlog, start, reset, prefix)
        try:
            for tid in ids:
                term = office_pty.get(tid)
                if term is None:
                    continue                         # 一覧との競合＝その id だけ exit null（接続全体は殺さない）
                backlog, start, reset, prefix, viewer = term.subscribe(
                    froms.get(tid), viewer=office_pty.mux_viewer(shared, tid))
                subs[tid] = (term, viewer, backlog, start, reset, prefix)

            def send(kind, payload):
                self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode("ascii"))
                self.wfile.flush()

            def send_exit(tid, code):
                send("exit", json.dumps({"id": tid, "code": code}, separators=(",", ":")))

            self._send_sse_headers()
            for tid in ids:
                if tid not in subs:
                    send_exit(tid, None)
                    continue
                term, _viewer, backlog, start, reset, prefix = subs[tid]
                hello = {**term.public(), "from": start, "reset": reset}
                if prefix:
                    hello["modes"] = office_pty.b64(prefix)
                send("hello", json.dumps(hello, separators=(",", ":")))
                for i in range(0, len(backlog), 32768):
                    send("out", f"{tid} {office_pty.b64(backlog[i:i + 32768])}")
            live = set(subs)                         # まだ exit が届いていない id
            carry = None                             # まとめ送りで引いた「次の周で扱う」1 件
            while live:
                if any(subs[tid][1].dropped for tid in live):
                    break                            # 遅すぎて切られた＝全 id の from で繋ぎ直してもらう
                if carry is not None:
                    item, carry = carry, None
                else:
                    try:
                        item = shared.get(timeout=3)  # 3 秒ごとに ping（単一 stream と同じ）
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                tid, payload = item
                if tid not in live:
                    continue                         # exit の後に残った印（追い出しの None 等）
                if payload is None:
                    break                            # 追い出された／溢れた＝接続ごと閉じる
                if isinstance(payload, tuple):
                    send_exit(tid, payload[1])
                    live.discard(tid)
                    continue
                # 同じ端末の出力が続く間だけ 1 つにまとめる。違う端末・exit を引いたら put で戻さず carry へ
                # （戻すとキューの末尾に回り、その端末の後続より後になる＝順序が崩れる）
                chunk = bytearray(payload)
                while len(chunk) < 65536:
                    try:
                        nxt = shared.get_nowait()
                    except queue.Empty:
                        break
                    if nxt[0] == tid and isinstance(nxt[1], (bytes, bytearray)):
                        chunk += nxt[1]
                    else:
                        carry = nxt
                        break
                send("out", f"{tid} {office_pty.b64(bytes(chunk))}")
        except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout, OSError):
            pass
        finally:
            for term, viewer, *_ in subs.values():
                term.unsubscribe(viewer)

    def _deny(self, code=403, msg="forbidden"):
        body = json.dumps({"ok": False, "error": msg}, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _host_ok(self):
        # Hostがループバック以外＝別名でこのサーバーに解決させた疑い（DNSリバインディング）
        host = self.headers.get("Host", "")
        return not host or bool(_LOOPBACK_HOST.match(host))

    def _csrf_ok(self):
        # 状態変更POSTは X-Office-Local 必須。カスタムヘッダはCORSプリフライトを誘発し、
        # このサーバーはOPTIONSを許可しない → 別オリジンのWebページからは投げられない。
        if self.headers.get("X-Office-Local") != "1":
            return False
        origin = self.headers.get("Origin")
        return not origin or bool(_LOOPBACK_ORIGIN.match(origin))

    def _csrf_strict(self):
        """R100-0: 権限を動かす POST（承認への回答・スマホの登録/失効・遠隔実行の許可リスト・封書の ON）は
        **Origin 必須**（loopback）＋ Sec-Fetch-Site があれば same-origin。
        loopback＋X-Office-Local は「同じユーザーの任意のプロセス」であって「Mac の前の人間」ではない
        （curl 1 本で付けられる）。Origin を要求すると、ブラウザの画面操作以外の素朴な呼び出しは止まる。
        ★Origin も偽装はできる＝完全な境界ではない（docs/security-notes.md）。だから allow と登録は通知も出す。"""
        if not self._csrf_ok():
            return False
        if not _LOOPBACK_ORIGIN.match(self.headers.get("Origin") or ""):
            return False
        site = self.headers.get("Sec-Fetch-Site")
        return site is None or site == "same-origin"

    def _activity(self, route):
        if self.client_address[0] not in ("127.0.0.1", "::1") or not self._csrf_ok():
            return self._deny(403, "cross-site request blocked")
        qs = parse_qs(self.path.partition("?")[2], keep_blank_values=True)
        allowed = {"since", "sid", "limit"} if route == "/api/timeline" else {"day", "since"}
        if any(key not in allowed or len(values) != 1 or not values[0] or len(values[0]) > 128
               for key, values in qs.items()):
            return self._deny(400, "bad query")
        try:
            since = float(qs["since"][0]) if "since" in qs else None
            if route == "/api/timeline":
                data = office_timeline.timeline_json(_HOME, since=since if since is not None else 0,
                    sid=qs.get("sid", [""])[0], limit=int(qs.get("limit", ["200"])[0]))
            else:
                data = office_timeline.digest_json(_HOME, day=qs.get("day", [None])[0], since=since)
        except (ValueError, OverflowError, OSError):
            return self._deny(400, "bad query")
        self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        if not self._host_ok():
            return self._deny(403, "invalid host")
        route = self.path.split("?", 1)[0]
        if route in ("/api/timeline", "/api/digest"):
            return self._activity(route)
        if self.path.split("?", 1)[0] == "/api/events":
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            return self._events()
        if route in ("/api/term/list", "/api/term/stream", "/api/term/streams", "/api/term/targets", "/api/term/verdict"):
            # R99: 端末はこの Mac の前の人だけ（loopback＋CSRF）。中継・別オリジンからは届かない。
            if not self._loopback() or not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            if route == "/api/term/stream":
                return self._term_stream()
            if route == "/api/term/streams":
                return self._term_streams()          # R111-B0: 複数の端末を 1 接続で（多重化）
            if route == "/api/term/verdict":
                # R144-M3-S2b-1: 場所の札（判定・読み取りだけ・pid を返さない・office_json に載せない・要求のたびに取り直す）
                code, body = term_verdict_query(self.path.partition("?")[2])
                return self._send(code, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                  "application/json; charset=utf-8")
            if route == "/api/term/targets":
                # R144-M3-S2a: 新しく始める先の候補・使える置き場・旗の門の札（パスは返さない・office_json に載せない）
                return self._send(200, json.dumps(term_targets(), ensure_ascii=False).encode("utf-8"),
                                  "application/json; charset=utf-8")
            # 一覧を取りに来た＝コックピットが開いている（見えていない端末も「見られている」に数える）
            return self._send(200, json.dumps({"terms": office_pty.list_public(touch=True),
                                               "max": office_pty.MAX_TERMS}).encode("utf-8"),
                              "application/json; charset=utf-8")
        if route == "/api/hosts":
            # R142-S3a: 置き場の地図（会話と tmux の窓の対応・正本= docs/hosts.md）。この Mac の前の画面だけ（loopback＋CSRF）・
            # office_json に載せない（中継に出ない）。呼ばれたときだけ引く（画面が見ている間だけ・10 秒まで使い回す）
            if not self._loopback() or not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            return self._send(200, json.dumps(office_hosts.hosts_json(), ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")
        if route in ("/api/boss/brief", "/api/boss/report", "/api/boss/drafts"):
            # R143-S1a-2: ボスの常時のまとめ（AI なし・本文なし・office_json に載せない＝中継と MCP に出ない）。loopback＋CSRF。
            # 走査で呼び手を待たせない＝裏で作った最後の値を即返す（初回は warming・OFFICE_BOSS=0 は disabled）。docs/boss.md
            # R143-S2a: report＝まとめ＋「返事の提案」（終わった人の返事の末尾から正規表現で拾った行だけ・手元の画面だけ・書かない）
            # R143-S2b: drafts＝AI なしの下書き（推しの行を固定の型に入れた文・宛先の会話の id つき＝画面の入力欄に置くだけ・
            # ボスは送らない・投函へ回す道は無い＝送るのは人の送信ボタンが叩く既存の口だけ）
            if not self._loopback() or not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            boss = _boss()
            if route == "/api/boss/brief":
                # 12/01: `?notify=1`＝押すとボスが開く頁（通知を許した明るい画面）＝引き取りを待っている知らせを付ける（docs/boss.md 9 節）
                page = parse_qs(self.path.partition("?")[2]).get("notify") == ["1"]
                value = boss.brief(page=page)
            else:
                value = {"/api/boss/report": boss.report, "/api/boss/drafts": boss.drafts}[route]()
            return self._send(200, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        elif self.path.startswith("/api/office"):
            # M4: 他GETと同様CSRFゲートを掛ける。office_json は templates全文・recipes・
            # results.output・question本文を含み、かつ res_summary() が**ユーザーのAPIキーで
            # 外部HTTP**を誘発する（純粋な読取ではない）＝任意Webページからの副作用を防ぐ。
            # ローカルUIの api() は GET にも X-Office-Local を付けるのでUI側の変更は不要。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            data = office_json()
            self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            _funnel_ask_seen(data)               # R142-S1-0 ②: 返した後に、初めて画面へ出た掲示を計器へ（askId ごとに 1 回）
        elif route == "/api/diagnostics":
            # R105: β の「診断情報をコピー」。数と状態だけ（本文・フォルダ名・プロジェクト名は入れない＝office_diag）。
            # 見せてから本人が貼る＝テレメトリではない。ローカル UI 専用（office と同じ CSRF 境界）
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            log_dir = next((d for d in (ROOT.parent / "logs", ROOT / "logs") if d.is_dir()), None)
            # plan.md #5: この本文だけ _LANG（サーバーの設定言語）固定で、UIの表示言語（デモの既定=英語・
            # 設定で切替えた言語）と食い違っていた。クライアントが今見ている言語を ?lang= で渡す
            # （beta.js）。不正値・無指定はサーバーの既定（_LANG）へ落とす。
            qs_lang = parse_qs(self.path.partition("?")[2]).get("lang", [""])[0]
            office = office_json()                     # 先に読む＝設定の言語（_LANG）が反映されてから既定を決める
            diag_lang = qs_lang if qs_lang in LANGS else (office.get("lang") if office.get("lang") in LANGS else _LANG)
            diag_env = office_diag.collect_env(log_dir)
            diag_env["funnelMiss"] = _ASK_SEEN_MISS[0]      # R142-S1-0 ②: 計器の書き損じの数だけ
            try:
                diag_env["identity"] = identity_summary()   # R144-M3-S1a: 識別の 1 行（数と閉じた鍵だけ）
            except Exception:                              # noqa: BLE001 - 診断の文は落とさない（行が出ないだけ）
                pass
            try:
                diag_env["flagGate"] = flag_gate_summary()  # R144-M3-S2a: 旗の門の 1 行（版と閉じた語だけ）
            except Exception:                              # noqa: BLE001 - 診断の文は落とさない（行が出ないだけ）
                pass
            try:
                diag_env["overlay"] = overlay_summary()     # R144-M3-S1b: agents の待ちの重ねの 1 行（直近の走査の数だけ）
            except Exception:                              # noqa: BLE001 - 診断の文は落とさない（行が出ないだけ）
                pass
            text = office_diag.build(office, diag_env, diag_lang)
            self._send(200, json.dumps({"text": text}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.split("?", 1)[0] == "/api/external/openclaw":
            # 外部接続の器はローカルUI専用。office_jsonへは混ぜない。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps(external_openclaw_json(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif route == APPROVAL_NOTIFY_ROUTE:
            # R142-S1-0 ①b: ⚙「許可の通知のまとめ」の今の値（loopback＋CSRF・office_json に載せない＝中継に出ない）
            if not self._loopback() or not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps({"ok": True, "on": approval_notify_batch()}).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif route == TMUX_FOCUS_ROUTE:
            # R142-S3a: ⚙「tmux の窓まで切り替える（試験中）」の今の値（loopback＋CSRF・office_json に載せない）
            if not self._loopback() or not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps({"ok": True, "on": tmux_focus_enabled()}).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif route == "/api/door/bots":
            # R128 #4: ⚙ の Bot パネルの一覧（名前・役・最後に動いた時刻・相談の有無・未読の数・消音・登録コマンド）。
            # 名前と役は Bot の行と同じ（中継にも載る）が、登録コマンドはこの Mac のパスを含む＝ローカル UI 専用（loopback＋CSRF・office_json に載せない）
            if not self._loopback() or not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps(door_bots_json(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/pair/list"):
            # 端末一覧（secretは含まないが label/id を晒すので）別オリジンGETを弾く。
            # UIの api() は GET にも X-Office-Local を付与するので同一オリジンは通る。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            # R87: 会話共有（dialogRelay）の状態も同じ画面で見せる＝📱スマホ連携が唯一の切替 UI
            cfg = load_config()
            self._send(200, json.dumps({"devices": list_devices(),
                                        "dialogRelay": cfg.get("dialogRelay") is True,
                                        "dialogAvailable": bool(dialog_seal.AVAILABLE)},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/approve/status"):
            # R100-1b: スマホから許可の状態（許可鍵の照合コード・今日の件数）もローカル UI 専用
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps(approve_status(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/keys/status"):
            # 接続情報とmaskedキーもローカルUI専用。pair/list と同じCSRF境界で守る。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps(keys_status(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/status_board"):
            # ローカル利用状況（プラン残・トークン消費）。secretではないが端末外に出さない値なので
            # pair/list と同様に別オリジンGETを弾く（UIの api() は X-Office-Local を付与）。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps(status_board.status_board_json(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/session/dialog"):
            # R86-B: セッションの実やり取り（シート会話ビューア）。会話本文を返す唯一の経路＝
            # loopback+CSRF配下のみ・office_json 非搭載（中継へ流れる経路が構造的に無い）。
            # 未知sessionは 200+空（fixture worldのシート開でも console error を出さない）。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            qs = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            session = (qs.get("session") or [""])[0]
            if not _SESSION_ID_RE.fullmatch(session or ""):
                return self._deny(400, "bad session")
            raw_depth = (qs.get("depth") or ["0"])[0] or "0"
            if not _DEPTH_RE.fullmatch(raw_depth) or int(raw_depth) > DIALOG_MAX_DEPTH:
                return self._deny(400, "bad depth")
            depth = int(raw_depth)
            p = _session_transcript(session)
            if not p:
                page = {"messages": [], "depth": depth, "maxDepth": DIALOG_MAX_DEPTH,
                        "hasMore": False, "total": 0}
            else:
                nbytes = DIALOG_DEPTHS[depth][0]
                # truncated の述語は tail_lines の欠け行破棄条件と同じ（size > nbytes）。
                # tail_lines も内部で stat するので厳密には二重＝読み中に窓境界を跨いで
                # 追記されると1周だけ hasMore が揺れる（次のポーリングで整合。実害は無い）。
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                page = dialog_page(tail_lines(p, nbytes), depth, truncated=size > nbytes)
            self._send(200, json.dumps({"ok": True, **page},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.split("?", 1)[0] == "/api/session/activity":
            # R121: 作業ビュー（Claude Code アプリ型）の行＝スマホの封書 term と同じ office_term の行（伏字済み）を Mac へ。
            # 門は /api/session/dialog と同じ（loopback+CSRF・office_json 非搭載＝中継へ流れる経路が無い）。未知 session は 200+空。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            ok, out = activity_page(parse_qs(self.path.split("?", 1)[1] if "?" in self.path else ""))
            if not ok:
                return self._deny(400, out)
            self._send(200, json.dumps({"ok": True, **out}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.split("?", 1)[0] == "/api/projects":
            # cwd を含むローカルパス一覧なので、別オリジンGETには公開しない。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps(projects_index.projects_json(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.split("?", 1)[0] == "/api/templates":
            # R82: 定型文の全文はローカルUIとoffice_json両方に出る（ユーザーが遠隔利用の
            # ために自分で保存した再利用フレーズ＝中継搬送は設計意図）。編集はローカルのみ。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            self._send(200, json.dumps({"templates": load_templates()},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.split("?", 1)[0] == "/api/recipes":
            # R79-10: 許可リストの全文（argv/cwd/env入り）はローカルUI専用。
            # 中継へ出るのは office_json の recipes_public（id/label/dangerousのみ）だけ。
            if not self._csrf_ok():
                return self._deny(403, "cross-site request blocked")
            recipes, errors = office_actions.load_recipes()
            self._send(200, json.dumps({"recipes": recipes, "errors": errors,
                                        "file": str(office_actions.RECIPES_FILE)},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.split("?", 1)[0] in ("/", "/index.html"):  # ?style= / ?demo= 等のクエリを許容
            # R52: 旧UI（office_page.html・?ui=legacy）はP7計画どおり削除済み＝常に新UI。
            page_f = ROOT / "ui" / "boot.html"
            try:
                page = page_f.read_text(encoding="utf-8")
            except OSError:
                page = PAGE_FALLBACK
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path.startswith("/ui/"):
            # 新UIのESM/CSS/フォント/three.js。ui_asset が ui/ 配下へ閉じ込める。
            f = ui_asset(self.path.split("?", 1)[0][len("/ui/"):])
            if f:
                self._send(200, f.read_bytes(), _UI_MIME[f.suffix])
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def _term_post(self, route, data):
        """R99: 端末の操作。do_POST の門（Host＋CSRF＋Origin＝R142-S1-0 から _STRICT_POST の /api/term/）を通ったあと、
        ここでも loopback を見る。"""
        if not self._loopback():
            return self._deny(403, "loopback required")

        def reply(code, obj):
            return self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")

        if route == "/api/term/open":
            # R144-M3-S2a: 道具・表の値・スマホから触る／名前・置き場を検めて、term_spec の argv で起こす（監査 term_open つき）
            code, out = _term_open(data)
            return reply(code, out)
        term = office_pty.get(data.get("id"))
        if term is None:
            return reply(404, {"ok": False, "error": "no_term", "message": "端末が見つかりません"})
        if route == "/api/term/input":
            raw = office_pty.unb64(data.get("data"))
            if raw is None:
                return reply(400, {"ok": False, "error": "bad_input"})
            return reply(200, {"ok": term.write(raw)})
        if route == "/api/term/resize":
            return reply(200, {"ok": term.resize(data.get("cols"), data.get("rows"))})
        if route == "/api/term/close":
            office_pty.close(term.id)            # 止めて、一覧からも外す
            return reply(200, {"ok": True})
        return self._deny(404, "not found")

    def _boss_post(self, route, data):
        """R143-S1a-2: ボスの POST（do_POST の門＝_STRICT_POST の /api/boss/＝Origin 必須を通った後・ここでも loopback を見る）。
        受けるのは閉じた表の値だけ（自由文を受けない・投函へ回さない）。数える口＝/api/boss/event・設定＝/api/boss/config。"""
        if not self._loopback():
            return self._deny(403, "loopback required")
        if route == "/api/boss/event":
            code, out = _boss().post_event(data)
        elif route == "/api/boss/notice":
            code, out = _boss().claim_notice(data)       # 12/01: 頁が知らせを出す前に引き取る（id だけ・自由文を受けない）
        elif route == "/api/boss/config":
            code, out = _boss().post_config(data)
        else:
            return self._deny(404, "not found")
        return self._send(code, json.dumps(out, ensure_ascii=False).encode("utf-8"),
                          "application/json; charset=utf-8")

    def do_POST(self):
        if not self._host_ok():
            return self._deny(403, "invalid host")
        if not self._csrf_ok():
            return self._deny(403, "cross-site request blocked")
        route = self.path.split("?", 1)[0]
        # 振り分けは self.path の前方一致（startswith）なので、判定も前方一致にそろえる
        # （完全一致だと /api/pair/newX が Origin 無しで振り分けの枝に入った・R100-0 のレビュー）。
        if route.startswith(_STRICT_POST) and not self._csrf_strict():
            office_boss.count_denied(route)       # R143-S1a-2: 拒否の件数を数だけ（M0 の警告の材料・ファイルへは裏で）
            return self._deny(403, "browser origin required")
        try:
            n = int(self.headers.get("Content-Length", 0))
            body_limit = 100_000
            data = json.loads(self.rfile.read(min(max(n, 0), body_limit)).decode("utf-8")) if n else {}
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        extra = {}
        if route.startswith("/api/term/"):
            return self._term_post(route, data)
        if route.startswith("/api/boss/"):
            return self._boss_post(route, data)
        if route in DOOR_BOT_ROUTES:
            # R128 #4: Bot パネル（上の _STRICT_POST の門＝Origin 必須を通った後・ここでも loopback を見る）。断りは code と口の文
            if not self._loopback():
                return self._deny(403, "loopback required")
            code, out = door_bot_post(route, data)
            return self._send(code, json.dumps(out, ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")
        if route == "/api/seen":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            try:
                result = office_timeline.mark_seen(_HOME)
            except OSError:
                return self._deny(500, "could not save seen time")
            return self._send(200, json.dumps(result).encode("utf-8"),
                              "application/json; charset=utf-8")
        elif route == "/api/project/arch":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            if "arch" not in data:
                return self._deny(400, "accessory required")
            ok, msg = set_project_arch(data.get("projectId"), data["arch"])
        elif route == "/api/avatar/style":
            # R91: アバター1体の見た目（アクセサリ・殻の色）。scope で個体/フォルダを選ぶ。
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            fields = {k: data[k] for k in ("arch", "color") if k in data}
            ok, msg = set_avatar_style(data.get("avatarId"), data.get("scope"), fields)
        elif self.path.startswith("/api/instruct"):
            try:
                ok, msg = post_instruction(data.get("session", ""), data.get("text", ""), src="local")
            except OSError as e:
                # relay は残置して再試行するが、ローカル UI には正直に失敗を返す（例外を握って接続を切らない）
                if str(data.get("session") or "").startswith("cx-"):
                    # R90-D10: Codex への一時障害（応答なし・起動不能）
                    ok, msg = False, L_now("Codex が応答しません（少し待ってからもう一度）",
                                           "Codex did not respond (try again shortly)")
                else:
                    # R142-S2a: 受信箱を読めない・書けない（権限・ディスク・入出力）。積んだ未配達を上書きしないために失敗で返す。
                    # 出すのは失敗の種類だけ（例外の文には道筋が入る）
                    ok, msg = False, L_now(f"受信箱に置けませんでした（{type(e).__name__}）。少し待ってからもう一度",
                                           f"Could not put this in the inbox ({type(e).__name__}). Try again shortly")
        elif route == "/api/approval/reply" and _is_bot_session(str(data.get("session") or "")):
            # R127: Bot（出勤の口）の相談への答え。掲示板は使わない＝言葉だけを口の inbox へ（allow は 400・askId で 1 件）
            ok, msg, extra = answer_bot(str(data.get("session")), data)
        elif route == "/api/approval/reply":
            # R86-H: 止まっているセッションへ「いま」答える（指示ポストは**ターンが終わるまで
            # 届かない**ので、承認まちの相手には構造的に届かなかった＝ユーザー報告の本体）。
            # ここは loopback+CSRF 配下＝Macの前の人間なので、実行の許可(allow)も出せる。
            sess = str(data.get("session") or "")
            want = str(data.get("askId") or "") or None
            asks = pending_approvals(sess)
            # R100-0: 答える相手は askId で 1 件に決める（同じセッションで 2 件並ぶと、表示されていない方に
            # allow が効いた＝実測）。askId 無しで通すのは、並んでいるのが移行窓の旧 hook の 1 件だけのとき。
            ask = next((a for a in asks if a["askId"] == want), None)
            if not asks:
                ok, msg = False, L_now(
                    "そのセッションはいま何も聞いていません（もう答えられたか、承認フックが未配線です）",
                    "that session is not asking anything right now")
            elif not ask:
                ok, msg = False, (L_now("その要求はもう終わっています（表示を更新してください）",
                                        "that request is already over (refresh the view)") if want
                                  else L_now("画面を読み込み直してください（どの要求への回答か分かりません）",
                                             "reload the page (the answer does not name its request)"))
            else:
                behavior = "allow" if data.get("behavior") == "allow" else "deny"
                text = str(data.get("message") or "")
                if behavior == "deny" and not text.strip():
                    ok, msg = False, L_now("回答の内容が空です", "empty answer")
                else:
                    try:
                        # R142-S1-0 ②: 画面の入口の記号 via（許可表だけ・write_approval_reply が検める）を回答ファイルへ
                        rec = write_approval_reply(sess, behavior, text, src="local", ask_id=ask["askId"],
                                                   extra={"via": data.get("via")})
                        if behavior == "allow":
                            # R100-0: 許可は必ず Mac に見える形で残す（同じユーザーの別プロセスが黙って allow を
                            # 書いても気づける）。本文はローカルの通知だけ（中継には出ない）。
                            # R142-S1-0 ①a: 通知は裏のスレッドで出す＝返事は通知を待たない。①b: 同じ 60 秒の分は 1 通にまとめ、
                            # 音は危ない段・段の分からない掲示・入口の印（回答ファイルに写った via）の無い許可だけ（⚙ で毎回に戻せる）
                            _notify_mac_approval(ask, rec.get("via"))
                        ok = True
                        msg = (L_now("許可しました", "approved") if behavior == "allow"
                               else L_now("回答を届けました", "answer delivered"))
                        extra = {"kind": ask["kind"], "askId": ask["askId"]}
                    except (OSError, ValueError) as e:
                        ok, msg = False, str(e)
        elif route == "/api/funnel":
            # R142-S1-0 ②: 画面の計器（_STRICT_POST の /api/funnel＝Origin 必須を通った後・ここでも loopback を見る）。
            # 受けるのは事象名（office_funnel.UI_EVENTS）と所要の ms だけ（ほかの鍵が 1 つでもあれば 400）・ファイルには度数の枠（記号）だけを書く
            if not self._loopback():
                return self._deny(403, "loopback required")
            rec, why = office_funnel.parse_ui(data)
            if rec is None:
                ok, msg = False, why
            elif not office_funnel.ui_rate_ok():
                return self._deny(429, "too many events")
            else:
                ok = office_funnel.append(_HOME, rec.pop("ev"), **rec)
                msg = "" if ok else "could not record"
        elif route == "/api/terminal/focus":
            # R53: ロボ→実ターミナルジャンプ（loopback+CSRF+Origin 配下＝R142-S1-0 から _STRICT_POST の /api/terminal/・
            # osascriptはローカル操作のみ）
            sess = data.get("session", "")
            if not re.fullmatch(r"[a-zA-Z0-9-]{8,64}", sess or ""):
                ok, msg = False, "session id が不正です"
            elif sess.startswith("oc-"):
                ok, msg = False, L_now("外部エージェントにローカルターミナルはありません",
                                       "external agents have no local terminal")
            else:
                ok, msg = focus_terminal(sess)
                if ok:
                    extra = {"app": msg}
        elif self.path.startswith("/api/project/pick"):
            ok, msg = pick_folder()
            if ok:
                extra = {"path": msg, "suggest": Path(msg).name}
        elif self.path.startswith("/api/project/new"):
            ok, msg, extra = add_project(
                data.get("path", ""), data.get("name", ""), data.get("role", ""),
                launch=bool(data.get("launch")))
        elif self.path == "/api/projects/launch":
            path = data.get("path")
            # R85-3: PCの「▶ プロジェクト起動」は launchable[]（projectId+名前のみ・パス非搬送）
            # から呼ぶため projectId でも引き当てる。解決は遠隔launch（_action_exec）と同じ
            # projects_index＝「過去に本当に開かれたプロジェクト」だけが対象。
            pid = str(data.get("projectId") or "")
            if not path and pid:
                for prj in (projects_index.projects_json().get("projects") or []):
                    p0 = prj.get("cwd") or ""
                    if p0 and project_id_for(p0) == pid:
                        path = p0
                        break
            try:
                valid_path = isinstance(path, str) and bool(path.strip()) and Path(path).is_dir()
            except (OSError, ValueError):
                valid_path = False
            if not valid_path:
                ok, msg = False, "フォルダが存在しません"
            else:
                ok = launch_claude(path)
                msg = "Terminalを起動できませんでした"
        elif self.path.startswith("/api/pair/new"):
            # secret を返すのは loopback+CSRF 済みのローカルUIのみ（_host_ok/_csrf_strict 配下）
            # R100-0: スマホの登録は「中継から指示を出せる端末」を増やす操作＝Mac の前での物理確認と通知
            # （同じユーザーの別プロセスが黙って端末を足せない）。
            label = short(str(data.get("label") or ""), 40)
            if not office_actions._confirm_local(
                    L_now(f"📱 新しいスマホを登録しますか？\n{label or '（名前なし）'}",
                          f"📱 Register a new phone?\n{label or '(unnamed)'}"),
                    L_now("登録", "Register")):
                ok, msg = False, L_now("Mac の確認でキャンセルされました", "cancelled on the Mac")
            else:
                dev = new_device(data.get("label", ""))
                pu = pair_url(dev)
                ok, msg = True, "発行しました"
                extra = {**dev, "pairUrl": pu, "relayConfigured": bool(pu), "qrSvg": pair_qr_svg(pu)}
                _notify_security(L_now("📱 スマホを登録しました", "📱 Phone registered"), label or dev.get("device_id", ""))
        elif self.path.startswith("/api/pair/revoke"):
            ok = revoke_device(data.get("device_id", ""))
            msg = "失効しました" if ok else "端末が見つかりません"
        elif self.path.startswith("/api/pair/extend"):
            # R116-S1b: つながりの延長＝中継から指示を出せる期間を延ばす操作＝新しい登録と同じく Mac の前での物理確認と通知。
            # ここでは「作り直してよい」の窓を開くだけ（秘密は作らない）。スマホがアプリを開くと rk を見て求め、封書で受け取る。
            dev_id = str(data.get("device_id") or "")
            rec = load_devices().get("devices", {}).get(dev_id)
            label = short(str((rec or {}).get("label") or dev_id), 40) if isinstance(rec, dict) else dev_id
            if not _device_live(rec, int(time.time())):
                ok, msg = False, L_now("延長できない端末です（失効・期限切れ・見つからない）",
                                       "This phone can't be extended (revoked, expired or unknown)")
            elif not office_actions._confirm_local(
                    L_now(f"📱 このスマホのつながりを 30 日延長しますか？\n{label}",
                          f"📱 Extend this phone's pairing by 30 days?\n{label}"),
                    L_now("延長", "Extend")):
                ok, msg = False, L_now("Mac の確認でキャンセルされました", "cancelled on the Mac")
            else:
                ok, msg, until = rekey_allow(dev_id)
                if ok:
                    extra = {"rekeyUntil": until}
                    with _lock:
                        _mark_written()
                    office_actions._audit({"kind": "rekey", "device": dev_id, "ts": int(time.time()), "state": "armed"})
                    _notify_security(L_now("📱 スマホの延長を受け付けました（スマホでアプリを開くと完了）",
                                           "📱 Phone extension armed (open the app on the phone to finish)"), label)
        elif self.path.startswith("/api/pair/rekey"):
            # R116-S1b: relay_agent が rky- の封筒をそのまま回す。署名も段（req／ack）もここで確かめ直す（relay_agent を信じない）。
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            ok, msg, extra = _pair_rekey(data)
        elif self.path.startswith("/api/templates/set"):
            ok, msg = save_templates(data.get("templates"))
            if ok:
                extra = {"templates": load_templates(), "message": msg}
        elif self.path.startswith("/api/recipes/set"):
            # R79-10: 許可リストの編集は**ここだけ**（loopback+CSRF＝Macの前の人間のみ）。
            # 遠隔からレシピを作る/変える経路は存在しない（電話が持てるのは登録済みidへの参照だけ）。
            recipes, errors = office_actions.validate_recipes(data)
            if errors:
                ok, msg = False, " / ".join(errors[:3])
            else:
                try:
                    office_actions.save_recipes(recipes)
                    ok, msg = True, f"{len(recipes)}件を保存しました"
                except OSError as e:
                    ok, msg = False, f"保存できません: {e}"
            extra = {"recipes": recipes, "errors": errors}
        elif self.path == "/api/hire":
            # R90-D11: ローカル（loopback+CSRF）からの雇用。パスは受け取らず projectId で引き当てる
            ok, msg, extra = hire_session(data.get("projectId"), data.get("prompt"), data.get("name") or "",
                                          worktree=bool(data.get("worktree")))
        elif self.path.startswith("/api/dialog/sealed"):
            # R87: 封緘するのは daemon（transcript を読める唯一のプロセス）。relay_agent は
            # dlg-封筒を検証してここへ 127.0.0.1 で回し、返る暗号文だけを中継へ載せる。
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            ok, msg, extra = _dialog_sealed(data)
        elif self.path.startswith("/api/approval/remote_set"):
            # R103-1: rst-（スマホから ON/OFF）。/api/approval/remote の前方一致より先に振り分ける
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            ok, msg, extra = _approve_remote_set(data)
        elif self.path.startswith("/api/approval/remote"):
            # R100-1b: relay_agent が apv- の封筒をそのまま回す。device_id も署名も**ここで**確かめ直す
            # （relay_agent を信じない・office_approve.approve の 14 段）。allow を書くのはその最後だけ。
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            ok, msg, extra = _approve_remote(data)
        elif self.path.startswith("/api/approve/enroll_ticket"):
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            dev_id = str(data.get("device") or "")
            ok, msg, ticket = office_approve.new_ticket(dev_id, data.get("projects", "*"), load_devices())
            if ok:
                url, _tok = relay_config()
                link = f"{url}/app/#v=1&enr={ticket}&d={dev_id}" if url else ""
                extra = {"ticket": ticket, "link": link, "qrSvg": pair_qr_svg(link),
                         "expires": int(time.time()) + office_approve.TICKET_TTL}
        elif self.path.startswith("/api/approve/enroll"):
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            ok, msg, extra = _approve_enroll(data)
        elif self.path.startswith("/api/approve/revoke"):
            ok = office_approve.revoke_key(str(data.get("device") or ""))
            msg = "失効しました" if ok else "許可鍵が見つかりません"
        elif self.path.startswith("/api/config/remote_approve"):
            # R100-1b: ON は Mac の前での物理確認（既定キャンセル・10 秒）＋通知。OFF は確認なし（いつでも止められる）。
            # R118（本人裁定 2026-10-13「常に ON」）: ON は期限なし（hours は読まない）
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            on = data.get("on")
            if on is True and not office_actions._confirm_local(
                    # R116-S0: 同意の文の正本は office_approve.remote_on_consent（各行 120 字以下・例は classify と突き合わせ済み）
                    office_approve.remote_on_consent(office_lang()),
                    L_now("ON にする", "Turn on")):
                ok, msg = False, L_now("Mac の確認でキャンセルされました", "cancelled on the Mac")
            else:
                ok, msg, until = office_approve.set_remote(on)
                if ok:
                    extra = {"until": until}
                    _notify_security(L_now("📱 スマホから許可", "📱 Phone approvals"),
                                     L_now("ON にしました（期限なし）", "turned on (no time limit)") if on is True
                                     else L_now("OFF にしました", "turned off"))
        elif self.path.startswith("/api/config/dialog_relay"):
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._deny(403, "loopback required")
            ok, msg = set_dialog_relay(data.get("on"))
            if ok:
                extra = {"dialogRelay": msg}
        elif route == APPROVAL_NOTIFY_ROUTE:
            # R142-S1-0 ①b: ⚙「許可の通知のまとめ」（_STRICT_POST の /api/config/host_＝Origin 必須を通った後・ここでも loopback を見る）。
            # 受けるのは {on: 真偽} だけ＝見せ方の設定（許可の決定・監査には触らない）
            if not self._loopback():
                return self._deny(403, "loopback required")
            ok, msg = set_approval_notify_batch(data.get("on"))
            if ok:
                extra = {"on": msg}
        elif route == TMUX_FOCUS_ROUTE:
            # R142-S3a: ⚙「tmux の窓まで切り替える（試験中）」（_STRICT_POST の /api/config/host_＝Origin 必須を通った後・ここでも
            # loopback を見る）。受けるのは {on: 真偽} だけ
            if not self._loopback():
                return self._deny(403, "loopback required")
            ok, msg = set_tmux_focus(data.get("on"))
            if ok:
                extra = {"on": msg}
        elif self.path.startswith("/api/action/exec"):
            # R79-10: 実行者は office_server（Automation TCC同意済み＝osascript経路を持つ）。
            # relay_agent は act-封筒を検証してここへ 127.0.0.1 で回すだけの配達員でいる。
            ok, msg, extra = _action_exec(data)
        elif self.path.startswith("/api/keys/set"):
            ok, msg = set_office_key(data.get("name"), data.get("value"))
        elif self.path.startswith("/api/providers/test"):
            ok, msg, extra = provider_test(data)                # R103-5: 接続テスト（Origin 必須・鍵は返さない）
        elif self.path.startswith("/api/lang"):
            ok, msg = set_lang(data.get("lang"))
            if ok:
                extra = {"lang": msg}
        elif self.path.startswith("/api/status_board/spend"):
            ok, msg = status_board.spend_apply(data)
        elif self.path.startswith("/api/status_board/fx"):
            ok, msg = status_board.fx_apply(data)
        elif self.path.startswith("/api/status_board/budget"):
            ok, msg = status_board.budget_apply(data)      # R63: 手動予算
        elif self.path.startswith("/api/status_board/ledger"):
            ok, msg = status_board.ledger_apply(data)
        else:
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps({"ok": ok, **(extra if ok else {"error": msg})},
                          ensure_ascii=False).encode("utf-8")
        self._send(200 if ok else 400, body, "application/json; charset=utf-8")

    def log_message(self, *args):
        pass


class _TsWriter:
    """行頭に時刻を前置するライター（daemonログで再起動・エラーの「いつ」を追えるようにする）。
    print() は本文と改行を別々に write するため、行単位でバッファして完全な行にだけ前置する。"""

    def __init__(self, stream):
        self._s = stream
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, text):
        with self._lock:
            self._buf += text
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self._s.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")
        return len(text)

    def flush(self):
        self._s.flush()

    def __getattr__(self, name):
        return getattr(self._s, name)


def _rotate_daemon_log(name, limit=5 * 1024 * 1024):
    """起動時ローテ（copy+truncate）。launchd が StandardOutPath の fd を O_APPEND で
    掴んだままなので rename は不可＝ .old へ写して元を truncate する（次の書込は先頭から）。"""
    d = os.environ.get("OFFICE_DATA")
    if not d:
        return
    p = Path(d).parent / "logs" / name
    try:
        if p.is_file() and p.stat().st_size > limit:
            p.with_name(p.name + ".old").write_bytes(p.read_bytes())
            os.truncate(p, 0)
    except OSError:
        pass


class _OfficeHTTPServer(ThreadingHTTPServer):
    """ブラウザが読み終わる前に閉じただけで25行のトレースバックを吐かない。

    実測（2026-08-28・本番ログ）: ページを閉じる/リロードするたびに socketserver が
    BrokenPipeError/ConnectionResetError のトレースバックを流し、**本物のエラーが
    その中に埋もれていた**（36件中36件がこれ）。切断は異常ではないので1行に畳む。
    それ以外の例外は今までどおり全文出す（握り潰さない）。

    listen キュー（backlog）は 128（既定は 5）。macOS は溢れた接続に即座に RST を返し、ブラウザは UI の
    ES モジュール（約 100 本）を HTTP/1.0（1 要求 1 接続）で一斉に取りに来る。負荷で accept が遅れると
    ERR_CONNECTION_RESET → 動的 import が落ちて「Couldn't load the UI」で止まっていた
    （2026-09-26 実測: 高負荷で 12 回中 2 回が起動失敗 → 128 で 12/12・リセット 0）。番人= tests/test_listen_backlog.py
    """
    request_queue_size = 128

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return                      # ブラウザが先に閉じただけ＝正常
        super().handle_error(request, client_address)


def _install_ts_logging(log_name):
    """serve経路のみで呼ぶ（--dump のJSON出力・mcp_office の stdout純度を汚さない）。
    TTY（手動起動の対話ターミナル）では素通し＝daemon/リダイレクト時だけ有効。"""
    if sys.stdout.isatty():
        return
    _rotate_daemon_log(log_name)
    sys.stdout = _TsWriter(sys.stdout)
    sys.stderr = _TsWriter(sys.stderr)


# ── デスクトップ通知と日報（R50-P7d） ─────────────────────────────
DAILY_DIR = _HOME / ".claude" / "office_daily"
DAILY_HOUR = 18                      # この時刻以降の最初の巡回で日報を出す


# ── R80: 中継の使用量（Cloudflare無料枠に対する今日の消費）─────────────────
# relay_agent（別プロセス）が中継から受け取った値をここへ書き、office_json 経由でUIへ出す。
# 「気づけないまま枠を割って中継が止まる」のを防ぐための観測点。秘密は含まない。
RELAY_USAGE_FILE = _HOME / ".claude" / "office_relay_usage.json"


def set_relay_usage(usage):
    """relay_agent から呼ばれる（同プロセスではない＝ファイル経由）。失敗は握る。"""
    if not isinstance(usage, dict):
        return False
    try:
        RELAY_USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = RELAY_USAGE_FILE.with_name(RELAY_USAGE_FILE.name + ".tmp")
        tmp.write_text(json.dumps({
            "rows": int(usage.get("rows") or 0),
            "limit": int(usage.get("limit") or 100000),
            "pct": int(usage.get("pct") or 0),
            "level": int(usage.get("level") or 0),
            "at": time.time(),
        }), encoding="utf-8")
        tmp.replace(RELAY_USAGE_FILE)
        return True
    except (OSError, TypeError, ValueError):
        return False


TEMPLATES_FILE = _HOME / ".claude" / "office_templates.json"
TEMPLATE_MAX = 8
TEMPLATE_LABEL_MAX = 20
TEMPLATE_TEXT_MAX = 120


def load_templates():
    """R82: ユーザー定義のクイック定型文（label/textのみ・上限つき）。壊れていれば空。"""
    try:
        raw = json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []
    out = []
    if isinstance(raw, list):
        for item in raw[:TEMPLATE_MAX]:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()[:TEMPLATE_LABEL_MAX]
            text = str(item.get("text") or "").strip()[:TEMPLATE_TEXT_MAX]
            if label and text:
                out.append({"label": label, "text": text})
    return out


def save_templates(items):
    """編集は loopback+CSRF のローカルUIのみ（レシピと同じ「作るのはMacの前だけ」）。"""
    if not isinstance(items, list):
        return False, "形式が不正です"
    if len(items) > TEMPLATE_MAX:
        return False, f"定型文は{TEMPLATE_MAX}件までです"
    clean = []
    for item in items:
        if not isinstance(item, dict):
            return False, "形式が不正です"
        label = str(item.get("label") or "").strip()
        text = str(item.get("text") or "").strip()
        if not label or not text:
            return False, "ラベルと本文の両方が必要です"
        if len(label) > TEMPLATE_LABEL_MAX or len(text) > TEMPLATE_TEXT_MAX:
            return False, f"ラベル{TEMPLATE_LABEL_MAX}字・本文{TEMPLATE_TEXT_MAX}字までです"
        clean.append({"label": label, "text": text})
    tmp = TEMPLATES_FILE.with_name(TEMPLATES_FILE.name + ".tmp")
    try:
        TEMPLATES_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, TEMPLATES_FILE)
    except OSError as e:
        return False, f"保存できません: {e}"
    return True, f"{len(clean)}件を保存しました"


_RES_CACHE = {"ts": 0.0, "data": None}
# R115-S3: 切れたキャッシュの更新（status_board の初回の全読み・外部 HTTPS＝プロバイダごとに最大 6 秒）を呼び手の外へ。
# daemon と relay_agent の常駐の main() が True（relay_agent の配達ループも外部のタイムアウトで止まる＝スマホの許可の配達が遅れる）。
# --once・--dump・tests は同期のまま。裏の更新は同時に 1 本だけ（_RES_BG・_RES_LOCK で守る・thread はテストが join する）
_ASYNC_RES = False
_RES_LOCK = threading.Lock()
_RES_BG = {"busy": False, "thread": None}


# R102-5: Mac の前に人がいるか（キーボード・マウスの無操作が MAC_ACTIVE_IDLE 秒未満）。いる間はスマホへ通知しない
# （Worker の sendAttnPushes が office.macActive を見る）。ioreg の HIDIdleTime（ナノ秒）を 5 秒ごとに 1 回（1 回 約 7ms）。
# 読めなければ None＝キーごと載せない（通知は従来どおり）。テストは OFFICE_FAKE_MAC_IDLE（秒）で差し替える。
MAC_ACTIVE_IDLE = 120
_MAC_ACTIVE = {"t": -1e9, "v": None}
_HID_IDLE_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def mac_active(now=None):
    fake = os.environ.get("OFFICE_FAKE_MAC_IDLE")
    if fake is not None:
        try:
            return 1 if float(fake) < MAC_ACTIVE_IDLE else 0
        except ValueError:
            return None
    now = time.time() if now is None else now
    if 0 <= now - _MAC_ACTIVE["t"] < 5:
        return _MAC_ACTIVE["v"]
    v = None
    try:
        out = subprocess.run(["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4", "-k", "HIDIdleTime"],
                             capture_output=True, text=True, timeout=2).stdout
        m = _HID_IDLE_RE.search(out or "")
        if m:
            v = 1 if int(m.group(1)) / 1e9 < MAC_ACTIVE_IDLE else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        v = None
    _MAC_ACTIVE.update(t=now, v=v)
    return v


def res_summary(now=None):
    """R82: office_json["res"] v2。旧キー(fiveHour/sevenDay/staleSec)は後方互換で温存し、
    providers[]（多プロバイダ最小ゲージ）を追加。60秒キャッシュ・fail-soft
    （補助データが office_json 本体を殺さない）。
    R115-S3: キャッシュが切れていれば、_ASYNC_RES（daemon・relay_agent の常駐）では裏で 1 本だけ更新して旧値（無ければ None
    ＝office-json.md の「取得不可時は null」）を即返す＝走査（と、その呼び手）が外部 HTTPS を待たない。旗 OFF は同期で更新する。"""
    now = time.time() if now is None else now
    cache = _RES_CACHE
    if now - cache["ts"] < 60:
        return cache["data"]
    if not _ASYNC_RES:
        return _res_refresh(now)
    with _RES_LOCK:
        if not _RES_BG["busy"] and now - cache["ts"] >= 60:     # 待つ間に裏の更新が終わっていたら起こし直さない
            _RES_BG["busy"] = True
            try:
                th = threading.Thread(target=_res_refresh_bg, args=(now,), name="office-res", daemon=True)
                _RES_BG["thread"] = th
                th.start()
            except RuntimeError:                # スレッドを起こせない＝旧値を返し、次の呼び出しで再試行
                _RES_BG["busy"] = False
    return cache["data"]


def _res_refresh(now):
    """res の値を作り直してキャッシュへ置く（外部 HTTPS を含みうる・例外は外へ出さない）。"""
    data = None
    try:
        data = status_board.claude_gauge_public(now)
    except Exception:
        data = None
    try:
        g = status_board.gauges_public(now)
        if g and g.get("providers"):
            data = dict(data or {})
            data["providers"] = g["providers"]
    except Exception:
        pass
    cache = _RES_CACHE
    cache["data"] = data                        # 値を先に・時刻を後に（裏の更新の途中で読んだ呼び手が新しい時刻と古い値を組まない）
    cache["ts"] = now
    return data


def _res_refresh_bg(now):
    try:
        _res_refresh(now)
    finally:
        with _RES_LOCK:
            _RES_BG["busy"] = False


_LAUNCHABLE_CACHE = {"ts": 0.0, "data": []}


def launchable_projects(now=None):
    """R80.6: スマホの「▶ プロジェクトを起動」用の一覧。projectId＋表示名＋鮮度のみ＝
    **パスは1バイトも載せない**（中継に流れる前提。引き当ては exec_remote_action の launch と
    同じ projects_index＝過去に本当に開かれたプロジェクトだけ）。projects_index はディレクトリ
    走査を伴うので60秒キャッシュ（/api/office は数秒毎に呼ばれる）。"""
    now = time.time() if now is None else now
    cache = _LAUNCHABLE_CACHE
    if now - cache["ts"] < 60:
        return cache["data"]
    out = []
    try:
        for prj in (projects_index.projects_json(now).get("projects") or [])[:24]:
            path = prj.get("cwd") or ""
            if not path:
                continue
            out.append({"projectId": project_id_for(path),
                        "name": prj.get("name") or Path(path).name,
                        "ageSec": int(prj.get("ageSec") or 0)})
    except Exception:   # 補助データが office_json 本体を殺さない（fail-soft）
        out = []
    cache["ts"] = now
    cache["data"] = out[:12]
    return cache["data"]


def relay_usage():
    """UI表示用（24時間以上古い値は出さない＝嘘の%を見せない）。"""
    try:
        d = json.loads(RELAY_USAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(d, dict) or time.time() - float(d.get("at") or 0) > 86400:
        return None
    return {"rows": d.get("rows"), "limit": d.get("limit"),
            "pct": d.get("pct"), "level": d.get("level")}


def _launch_target_for(project_id):
    """launch の cwd 引き当て。(target_cwd, label) を返す（不明は ("","")）。

    1) projects_index の cwd 直一致（従来）。
    2) R86-A: セッション単独アバターの派生projectId（sha1(cwd+"\\n"+session)）は index に
       無い → roster から cwd を引き当てる。ただし採用するのは **その cwd が projects_index
       の cwd 集合に在るときだけ**＝「遠隔から任意パスは起動できない」不変条件を維持
       （roster の cwd はローカル scan 由来で遠隔入力ではない）。"""
    index_rows = projects_index.projects_json().get("projects") or []
    for prj in index_rows:
        path = prj.get("cwd") or ""
        if path and project_id_for(path) == project_id:
            return path, prj.get("name") or Path(path).name
    known = {prj.get("cwd") for prj in index_rows if prj.get("cwd")}
    for p in (office_json().get("roster") or []):
        cwd0 = p.get("cwd") or ""
        if p.get("projectId") == project_id and cwd0 in known:
            return cwd0, p.get("title") or p.get("disp") or Path(cwd0).name
    return "", ""



# ── R99 Phase 2: コックピットの本物の端末 ／ R144-M3-S2a: 新しく始める ──────────────────────────────────
# 掟:
#   - **argv はサーバーが組む**（term_spec の 1 本＝置き場に依らない起動の引数の正本・~/.claude/plans/r142-r144-shared.md 4 節 #11）。
#     クライアントが渡せるのは道具（shell/claude/codex）・projectId・表の値（model・effort＝office_tools.check が ui/core/tools.json から
#     引き直す）・「スマホから触る」（真偽）と名前（office_tools.check_flags＝旗の許可リスト 1 つで検めた物だけ）・置き場 place（3 語）だけ
#     ＝画面から任意のコマンドや旗を起こす口は無い（起こした後に打つのは本人＝それが端末の仕事）。**指定しなければ旗を付けない**。
#   - cwd は projects_index に在る登録済みプロジェクトか、人が使った Codex の会話の cwd だけ（_term_cwd）。shell だけはホームでも開ける。
#   - claude は `--session-id <uuid>` で起こす＝**どの端末がどのセッションかを推測でなく確定で持つ**
#     （外で起きたセッションの pty は奪えないので、対応が取れるのはここで起こしたものだけ）。
#   - 続きから開く（resume）はこの口で受けない（S2b-2 の /api/term/resume）。
#   - 出力は office_pty のメモリにだけ在る。office_json にも /api/events にも載せない。候補（/api/term/targets）も載せない・パスを返さない。
#   - loopback+CSRF のみ（do_GET/do_POST の門＋ここでも loopback を見る）。中継からは届かない。POST は Origin 必須（_STRICT_POST）。
TERM_KINDS = ("shell", "claude", "codex")


def _login_shell():
    """本人のログインシェル。OFFICE_PTY_SHELL（テスト注入口）> パスワードDB > /bin/zsh。"""
    override = os.environ.get("OFFICE_PTY_SHELL")
    if override:
        return override if os.access(override, os.X_OK) else None
    try:
        import pwd
        sh = pwd.getpwuid(os.getuid()).pw_shell
    except (ImportError, KeyError):
        sh = ""
    if sh and os.path.isabs(sh) and os.access(sh, os.X_OK):
        return sh
    return "/bin/zsh" if os.access("/bin/zsh", os.X_OK) else None


def _launch_context(kind, cwd):
    """起動の場（R144-M3-S2a）を 1 回だけ決める → {"home", "cwd", "env"}。端末はこの cwd と env で起こし、旗の門は**同じ cwd と
    env** で CLI の版を引き（プロジェクトごとに版を切り替える shim でも、起こす版と同じ版を鍵にする）、同じ HOME の下の設定を比べる。
    env は _pty_env（_launch_home の HOME）の 1 本。"""
    home = _launch_home()
    bin_ = _claude_bin() if kind == "claude" else _codex_bin() if kind == "codex" else None
    return {"home": home, "cwd": cwd, "env": _pty_env(bin_, _login_shell(), home)}


def _pty_env(bin_, shell, home=None):
    """端末の子の env。_child_env（最小集合・秘密は渡さない）に、端末として要るものだけ足す。home＝起動の前に決めた
    _launch_home（旗の門が比べる設定と同じ道筋・省略は今の _launch_home）。"""
    env = _child_env(bin_)
    if home:
        env["HOME"] = home
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    if not user:
        try:
            import pwd
            user = pwd.getpwuid(os.getuid()).pw_name
        except (ImportError, KeyError):
            user = ""
    env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor",
                "LANG": os.environ.get("LANG") or "en_US.UTF-8"})
    if shell:
        env["SHELL"] = shell
    if user:
        env["USER"] = env["LOGNAME"] = user
    return env


# 置き場（本人の裁定 2026-11-20＝両方・始めるときに選ぶ・正本の 4 節 #8）: app＝アプリ専用の置き場（型 A・R142-S3b-1 がつなぐ）／
# borrow＝自分の tmux に（間借り・R142-S4c がつなぐ）／pty＝アプリの端末（常に使える・同時 MAX_TERMS 本まで）。
# 型 A の会話を起こす新しい HTTP の口は作らない＝この口が place で選び、同じ term_spec の argv を置き場の起こし口へそのまま渡す。
# _PLACE_OPENERS は器: つなぐ段が {"usable": () -> 真偽, "open": (project_id, argv, env, cwd) -> (公開の形, 理由コード)} を入れる。
# 入るまで app・borrow は使えない（place_unavailable）＝S2a で使えるのはアプリの端末だけ。
TERM_PLACES = ("app", "borrow", "pty")
_PLACE_OPENERS = {"app": None, "borrow": None}
TERM_MODES = ("new",)            # 続きから（S2b-2）・分けて開く（S3）は後の段が足す
TERM_TARGETS_MAX = 24
_TERM_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _place_usable(place):
    """その置き場がいま使えるか（pty は常に・app と borrow はつないだ段の usable が真のときだけ）。照会の失敗は使えない。"""
    if place == "pty":
        return True
    hook = _PLACE_OPENERS.get(place)
    try:
        return bool(hook and hook["usable"]())
    except Exception:  # noqa: BLE001 - 置き場の照会の失敗は「使えない」側
        return False


def _term_places():
    """使える置き場の一覧と既定（省略時）: 型 A が使えれば型 A・使えなければアプリの端末（間借りは明示したときだけ＝本人の tmux へ黙って窓を足さない）。"""
    usable = [p for p in TERM_PLACES if _place_usable(p)]
    return {"usable": usable, "default": "app" if "app" in usable else "pty"}


def _term_place(kind, raw, given=True):
    """引数 place → (置き場, 理由コード)。既定（使える中の既定）を使うのは鍵が無いとき（given=False）だけ・明示の値は 3 語だけ
    （null・空・型違いを含めて 3 語以外は bad_place）・使えない置き場は place_unavailable（黙って別の置き場へ替えない）。
    シェルはアプリの端末だけ。"""
    if not given:
        return ("pty" if kind == "shell" else _term_places()["default"]), ""
    if not isinstance(raw, str) or raw not in TERM_PLACES:
        return None, "bad_place"
    if (kind == "shell" and raw != "pty") or not _place_usable(raw):
        return None, "place_unavailable"
    return raw, ""


def term_spec(kind, session, model, effort, mode, extra_flags=(), launch=None):
    """起動の引数の正本（置き場に依らない 1 本・正本の 4 節 #11）→ (argv, gate, 理由コード)。理由コードが空でなければ起こさない。
    model・effort は表の値（office_tools.check で引き直す・""＝指定なし）、extra_flags は旗の許可リスト（office_tools.check_flags）で
    検め直す＝呼び手を信じない。**指定しなければ旗を付けない**（いつも打つ claude・codex と同じ）。
    Claude: [bin, --session-id <session>, (--model m)?, (--effort e)?, *旗]／Codex: [bin, (-m m)?, (-c model_reasoning_effort=e)?]／
    シェル: [shell, -il]。gate は model か effort を付けるときだけ＝旗の門の控え（起動の前の既定の設定・起こせたら _flag_gate_arm へ）。
    launch＝起動の場（呼び手が _launch_context で 1 回決める {home, cwd, env}・省略は常駐の場）＝旗の門は同じ cwd と env で版を引き、
    同じ HOME の下の設定を控える。argv は launch に依らない。"""
    if kind not in TERM_KINDS:
        return None, None, "bad_kind"
    if mode not in TERM_MODES:
        return None, None, "bad_mode"
    m, e = office_tools.check(kind, model, effort)
    if m is None:
        return None, None, "bad_model"
    if e is None:
        return None, None, "bad_effort"
    flags, why = office_tools.check_flags(kind, extra_flags)
    if why:
        return None, None, why
    if kind == "shell":
        shell = _login_shell()
        return ([shell, "-il"], None, "") if shell else (None, None, "no_shell")
    if kind == "claude":
        bin_ = _claude_bin()
        if not bin_:
            return None, None, "no_claude"
        if not isinstance(session, str) or not _TERM_UUID.fullmatch(session):
            return None, None, "bad_session"
        argv = [bin_, "--session-id", session] + (["--model", m] if m else []) + (["--effort", e] if e else [])
    else:
        bin_ = _codex_bin()
        if not bin_:
            return None, None, "no_codex"
        if session is not None:
            return None, None, "bad_session"
        argv = [bin_] + (["-m", m] if m else []) + (["-c", "model_reasoning_effort=" + e] if e else [])
    gate = None
    if m or e:
        gate, why = _flag_gate_open(kind, bin_, launch or _launch_context(kind, None))
        if why:
            return None, None, why
    return argv + list(flags), gate, ""


def _term_cwd(kind, project_id):
    """projectId → (cwd, 理由コード)。Claude の記録（projects_index と roster＝_launch_target_for）か、人が使った Codex の会話の cwd
    （source_codex.local_projects＝候補と同じ絞り）だけ＝任意のパスでは起こさない。shell は引き当てられなければホームで開く。"""
    cwd = ""
    if project_id:
        cwd, _label = _launch_target_for(str(project_id))
        if not cwd and kind != "shell" and isinstance(project_id, str) and re.fullmatch(r"[0-9a-f]{12}", project_id):
            cwd = next((row["cwd"] for row in source_codex.local_projects(_HOME, project_id_for, source_codex.TARGETS_SCAN)
                        if row["projectId"] == project_id), "")
    if not cwd and kind != "shell":
        # claude/codex はプロジェクトの中でだけ起こす（どの仕事か分からないセッションを作らない）
        return None, "no_project"
    # シェルはフォルダが引き当てられなくてもホームで開く（Codex のセッションなど、
    # projects_index に無いフォルダは普通に在る。そこで「開けない」にすると＋が死ぬ）
    return cwd or str(Path.home()), ""


def _term_request(data):
    """POST /api/term/open の本文 → (要求, 理由コード)。読む鍵は kind・projectId・cols・rows・model・effort・remoteControl・name・place だけ
    （ほかの鍵は読まない）。resume・replaceTerm は断る（続きから開くのは S2b-2 の口）。旗の文字列そのものは受けない＝
    remoteControl（真偽）と name（文字列）からサーバーが --remote-control・-n <名前> に組み、旗の許可リストで検める。"""
    kind = data.get("kind")
    if kind not in TERM_KINDS:
        return None, "bad_kind"
    if data.get("resume") is not None or data.get("replaceTerm") is not None:
        return None, "bad_resume"
    place, why = _term_place(kind, data.get("place"), "place" in data)
    if why:
        return None, why
    remote, name = data.get("remoteControl"), data.get("name")
    if not (remote is None or type(remote) is bool) or not (name is None or isinstance(name, str)):
        return None, "bad_flag"
    flags, why = office_tools.check_flags(kind, (["--remote-control"] if remote else []) + (["-n", name] if name else []))
    if why:
        return None, why
    model, effort = office_tools.check(kind, data.get("model"), data.get("effort"))
    if model is None:
        return None, "bad_model"
    if effort is None:
        return None, "bad_effort"
    return {"kind": kind, "place": place, "model": model, "effort": effort, "flags": flags,
            "projectId": data.get("projectId"), "cols": data.get("cols"), "rows": data.get("rows")}, ""


def _term_launch(req):
    """検めた要求 → cwd・会話の id・argv（term_spec）・子の環境 → 置き場の分岐で起こす → (返す形, 理由コード)。"""
    kind = req["kind"]
    cwd, why = _term_cwd(kind, req["projectId"])
    if why:
        return None, why
    session = str(uuid.uuid4()) if kind == "claude" else None
    # 起動の場（HOME・cwd・env）を起動の前に 1 回だけ決める＝旗の門の版の照会と前後の比べも、端末と同じ場を使う
    launch = _launch_context(kind, cwd)
    argv, gate, why = term_spec(kind, session, req["model"], req["effort"], "new", req["flags"], launch=launch)
    if why:
        return None, why
    # 子の環境は _pty_env（_child_env に端末として要る物だけ＝USER・LOGNAME を含む・鍵になりうる変数は渡さない）
    env = launch["env"]
    watch = None                       # 旗の門が窓の間の生死を見る端末の id（置き場の起こし口は生死を答えない＝None）
    if req["place"] == "pty":
        # R144-M3-S1c: Claude の端末は一覧の pid の行で会話を結ぶ（linked・/clear の追従＝term_link_once・正の観測だけ）
        term, why = office_pty.open_term(argv, cwd=cwd, env=env, cols=req["cols"], rows=req["rows"], kind=kind,
                                         session=session, project_id=req["projectId"] or None,
                                         linked=kind in session_identity.LINK_KINDS)
        if term is None:
            return None, why
        out, watch = {"place": "pty", "term": term.public()}, term.id
    else:
        hook = _PLACE_OPENERS.get(req["place"])
        try:
            public, why = hook["open"](req["projectId"], list(argv), dict(env), cwd)
        except Exception:  # noqa: BLE001 - 置き場の起こし口の例外は「起こせなかった」
            public, why = None, "spawn_failed"
        if why or public is None:
            return None, why or "spawn_failed"
        out = {"place": req["place"], "window": public}
    if gate:
        _flag_gate_arm(gate, watch)
    return out, ""


def _audit_term_open(data, req, why, t0):
    """監査 term_open（正本の 4 節 #22）: 道具・指定の有無・置き場・結果コード・所要だけ。本文・パス・cwd・名前・モデルと effort の値は
    書かない。置き場は 3 語のどれかのときだけ書く（断った要求は本文の place が 3 語のときだけ）。"""
    kind = data.get("kind")
    rec = {"kind": "term_open", "ts": int(time.time()), "tool": kind if kind in TERM_KINDS else "other",
           "model": data.get("model") not in (None, ""), "effort": data.get("effort") not in (None, ""),
           "remoteControl": data.get("remoteControl") is True,
           "name": isinstance(data.get("name"), str) and data.get("name") != "",
           "result": why or "ok", "ms": int((time.monotonic() - t0) * 1000)}
    place = req["place"] if req else data.get("place")
    if isinstance(place, str) and place in TERM_PLACES:
        rec["place"] = place
    office_actions._audit(rec)


def _term_open(data):
    """POST /api/term/open → (HTTP の番号, 返す形)。起こせたら旗の門の比べ直しを仕掛ける。断った要求も含めて監査 term_open に 1 行。"""
    t0 = time.monotonic()
    req, why = _term_request(data)
    out = None
    if not why:
        out, why = _term_launch(req)
    if why and why not in _TERM_ERRORS:
        why = "spawn_failed"
    _audit_term_open(data, req, why, t0)
    if why:
        code, msg = _TERM_ERRORS[why]
        return code, {"ok": False, "error": why, "message": msg}
    return 200, {"ok": True, **out}


TARGET_HINT_MAX = 40


def _target_name(name, cwd):
    """候補の名前: 人が付けた表示名（projects_index の name）がパスの形（区切り / か \\ を含む・~ で始まる）か空なら、フォルダの
    末尾の名前に置き換える（応答に道筋を出さない）。末尾の名前も空（/ の直下＝根）なら空＝候補にしない。"""
    text = name if isinstance(name, str) else ""
    if not text.strip() or "/" in text or "\\" in text or text.startswith("~"):
        text = os.path.basename(os.path.normpath(cwd))
    return text


def _target_hint(cwd):
    """同じ名前の候補を見分ける 1 語＝親フォルダの名前（絶対パス・ホームからの道筋は返さない）。親がホームそのものなら「~」
    （フォルダの名前＝ユーザー名を出さない）・親の名前が無い（/ の直下）なら空。表示できない字は落とし、TARGET_HINT_MAX 字まで。"""
    parent = os.path.dirname(os.path.normpath(cwd))
    if parent in {os.path.normpath(str(_HOME)), os.path.normpath(_launch_home())}:
        return "~"
    word = "".join(ch for ch in os.path.basename(parent) if ch.isprintable() and ch not in "/\\")
    return word[:TARGET_HINT_MAX]


def term_targets():
    """GET /api/term/targets（ローカル専用・office_json に載せない・**パスを返さない**）→ 新しく始める先の候補（新しい順に
    TERM_TARGETS_MAX 件まで・{projectId, name, claude, codex, hint?}）・使える置き場の一覧と既定・道具ごとの旗の門の札。
    候補＝Claude の記録（projects_index）＋人が使った Codex の会話の cwd（source_codex.local_projects）。どちらも worktree の根・
    一時の置き場・実在しないフォルダは外す（自動の仕事の跡で候補の枠を埋めない）。同じフォルダは 1 件に畳む。
    返す候補の中で名前がぶつかった物にだけ hint（_target_hint＝親フォルダの名前 1 語）を添える。"""
    items = {}
    try:
        rows = projects_index.projects_json().get("projects") or []
    except Exception:  # noqa: BLE001 - 候補の読みの失敗は空の候補（選び口は「まだありません」と出す）
        rows = []
    for prj in rows:
        cwd = prj.get("cwd") if isinstance(prj, dict) else None
        if (not isinstance(cwd, str) or "\x00" in cwd or not os.path.isabs(cwd) or source_codex.scratch_folder(cwd)
                or not os.path.isdir(cwd)):
            continue
        name = _target_name(prj.get("name"), cwd)
        pid = project_id_for(cwd)
        if name and pid not in items:
            at = prj.get("lastActive")
            items[pid] = {"projectId": pid, "name": name, "claude": True, "codex": False,
                          "at": float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0, "cwd": cwd}
    for row in source_codex.local_projects(_HOME, project_id_for, TERM_TARGETS_MAX * 2):
        item = items.get(row["projectId"])
        name = _target_name(row["name"], row["cwd"])
        if item:
            item["codex"], item["at"] = True, max(item["at"], row["at"])
        elif name:
            items[row["projectId"]] = {"projectId": row["projectId"], "name": name, "claude": False, "codex": True,
                                       "at": row["at"], "cwd": row["cwd"]}
    ordered = sorted(items.values(), key=lambda it: it["at"], reverse=True)[:TERM_TARGETS_MAX]
    names = collections.Counter(it["name"] for it in ordered)
    targets = []
    for it in ordered:
        out = {k: it[k] for k in ("projectId", "name", "claude", "codex")}
        hint = _target_hint(it["cwd"]) if names[it["name"]] > 1 else ""
        if hint:
            out["hint"] = hint
        targets.append(out)
    return {"ok": True, "targets": targets,
            "places": _term_places(), "gate": {kind: _flag_gate_view(kind) for kind in ("claude", "codex")}}


# ── R144-M3-S2a: 旗の門（既定のモデルを書き換えないための実行時の門・計画 3.5 の (c)(d)）──────────────────────
# 旗つきの起動（--model／--effort／-m／-c）のたびに、起動の前の既定の設定（子に渡す HOME＝_launch_home の下の
# .claude/settings.json の model・effortLevel／.codex/config.toml の先頭の model・model_reasoning_effort）を控え、FLAG_GATE_WAIT 秒後に
# 同じ道筋を比べ直す。不変で、起こした端末の子が窓の間ずっと動いていたらその版を手元の台帳（OFFICE_DATA/cli_attest_local.json・0600）に
# 「確かめた」、変わっていたら「旗を止めた」（変わった鍵の名前と時刻だけ・値は書かない）と書き、通知・監査・選び口に「変わった鍵の名前と
# 前の値」を出す。「旗を止めた」版では以後 model・effort の指定を flag_blocked_version で断る（指定なしでは開ける）。止めた版は常駐の
# メモリ（_FLAG_BLOCKED）にも持つ＝台帳に書けなくても、その常駐の間は止まる（書けなかったことも通知と監査へ）。設定 cliFlagsStrict
# （既定は偽）が真のときは「確かめた」が無い版でも断る。版は CLI の --version の接尾辞まで含めた文字列（台帳の鍵）・旗つきの起動では
# 実際に起こす実体の版をその場で引き直す（控えを使わない）・選び口の札と診断は CLI_VERSION_TTL 秒の控え。設定が読めたと言い切れない形
# （TOML の引用・点つきの鍵・インラインの表・複数行の文字列など・JSON の形違い）は比べない（unknown＝「確かめた」を書かない）。
# 新しい版の最初の 1 回は通す（設定の置き場の写しで先に確かめる形は U16 の後）。
# 台帳と控えは office_json・中継に載せない（I8）。開発者が段の関門で確かめた形と版は server/cli_attest.json（診断の差に使うだけ）。
FLAG_GATE_WAIT = 30.0
CLI_VERSION_TTL = 600.0
CLI_VERSION_RETRY = 30.0
FLAG_LEDGER_KEEP = 20
_SETTINGS_MAX = 4 * 1024 * 1024
_CLI_VERSION = {}                # (道具, 実体) → (取った時刻, 版 or None)
# 版の字面: x.y.z から、続く英数字・. + - まで（1.2.3-alpha.1・1.2.3+build）。末尾の . + - は落とす・32 字を超えれば読めない（None）
_CLI_VERSION_RE = re.compile(r"(?<![\d.])\d+\.\d+\.\d+[0-9A-Za-z.+-]*")
_VERSION_OK = re.compile(r"[0-9][0-9A-Za-z.+-]{0,31}")
_FLAG_KEYS = {"claude": ("model", "effortLevel"), "codex": ("model", "model_reasoning_effort")}
_FLAG_BLOCKED = {}               # (道具, 版 or "?") → {"keys", "prev"}＝この常駐の間に止めた版（台帳に書けなくても止める・前の値は選び口の札へ）


def _cli_version(kind, bin_, fresh=False, launch=None):
    """CLI の版（--version の最初の版の字面・接尾辞まで）。読めなければ None。モデルは呼ばない。
    launch なし＝常駐の場（今の cwd・_child_env）で引き、CLI_VERSION_TTL 秒持つ（読めなかった回は CLI_VERSION_RETRY 秒・選び口の札と
    診断の版）。fresh＝控えを使わずその場で引き直す（CLI が裏で更新された直後に古い版の判定で起こさない）。launch あり＝起動の場
    （_launch_context の cwd と env＝端末と同じ）でその場で引く（控えは使わず・書かない＝プロジェクトごとの版を常駐の場の控えに混ぜない）。"""
    if not bin_:
        return None
    now = time.monotonic()
    hit = _CLI_VERSION.get((kind, bin_))
    if launch is None and hit and not fresh and now - hit[0] < (CLI_VERSION_TTL if hit[1] else CLI_VERSION_RETRY):
        return hit[1]
    env = launch["env"] if launch else _child_env(bin_)
    cwd = launch.get("cwd") if launch else None
    rc, out, _err, why = office_proc.run_capture([bin_, "--version"], 3.0, env, limit=4096, cwd=cwd)
    found = _CLI_VERSION_RE.search(out.decode("utf-8", "replace")) if rc == 0 and not why else None
    text = found.group(0).rstrip(".+-") if found else ""
    version = text if _VERSION_OK.fullmatch(text) else None
    if launch is None:
        _CLI_VERSION[(kind, bin_)] = (now, version)
    return version


def _read_small(path, limit):
    """通常のファイルだけを limit バイトまで読む（FIFO で止まらない）。無い＝FileNotFoundError・大きすぎ／通常でない＝OSError。"""
    fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(limit + 1)
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > limit:
        raise OSError(errno.EFBIG, "too big")
    return raw


class _TomlUnknown(Exception):
    """設定を読めたと言い切れない（旗の門は比べない＝unknown）。"""


_TOML_BARE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
_TOML_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TOML_TIME = re.compile(r"\d{2}:\d{2}")


def _toml_top_strings(text, keys):
    """config.toml の、どの表にも属さない keys の値 → {鍵: 文字列 or None（無い）}。TOML の書き方に沿って文を 1 つずつ区切る
    （注釈・4 種の文字列・並び・インラインの表〔1.1 の改行と末尾の , も〕・数・真偽・日時〔日付と時刻の間の空白 1 つも〕を、
    対象の鍵に当たらない限り行の終わりまで飛ばす＝複数行の文字列や並びの中の「model = 」を鍵にしない）。
    対象の鍵に当たりうる形で、値を言い切れない物は _TomlUnknown: 引用した鍵（逃がし文字つきを含む）・点つきの鍵（model.x）・
    表の見出しの先頭（[model]・[[model]]・[ "model" ]）・文字列でない値（インラインの表・並び・数）・複数行の文字列・逃がし文字つきの
    値・同じ鍵の 2 回目。ほかに、文の区切りを読めない形（閉じない文字列や並び・行の途中の余り・空の鍵・知らない字）も _TomlUnknown。"""
    n, out, seen, in_table = len(text), dict.fromkeys(keys), set(), False

    def ws(i):
        while i < n and text[i] in " \t":
            i += 1
        return i

    def gap(i):                        # 空白・改行・注釈（文の間と、並びの中）
        while i < n:
            if text[i] in " \t\n":
                i += 1
            elif text.startswith("\r\n", i):
                i += 2
            elif text[i] == "#":
                while i < n and text[i] not in "\r\n":
                    i += 1
            else:
                break
        return i

    def eol(i):                        # 文の後ろ: 空白と注釈の後に行末か終わり
        i = ws(i)
        if i < n and text[i] == "#":
            while i < n and text[i] not in "\r\n":
                i += 1
        if i >= n:
            return n
        if text.startswith("\r\n", i):
            return i + 2
        if text[i] == "\n":
            return i + 1
        raise _TomlUnknown

    def one_line(i, quote):            # 1 行の文字列（基本は \ の次の字を飛ばす）→ (中身の字面, 次の位置)
        j = i + 1
        while j < n and text[j] not in "\r\n":
            if quote == '"' and text[j] == "\\":
                if j + 1 >= n or text[j + 1] in "\r\n":
                    raise _TomlUnknown
                j += 2
                continue
            if text[j] == quote:
                return text[i + 1:j], j + 1
            j += 1
        raise _TomlUnknown

    def multi_line(i, quote):          # 複数行の文字列（閉じの後ろに引用が 2 つまで続いてよい）→ 次の位置
        j, close = i + 3, quote * 3
        while j < n:
            if quote == '"' and text[j] == "\\":
                j += 2
                continue
            if text.startswith(close, j):
                j += 3
                for _ in range(2):
                    if j < n and text[j] == quote:
                        j += 1
                return j
            j += 1
        raise _TomlUnknown

    def key(i):                        # 点つきの鍵 → (次の位置, [(区切り, 引用の字か "")])
        segs = []
        while True:
            i = ws(i)
            if i < n and text[i] in "\"'":
                quote = text[i]
                seg, i = one_line(i, quote)
                segs.append((seg, quote))
            else:
                j = i
                while j < n and text[j] in _TOML_BARE:
                    j += 1
                if j == i:
                    raise _TomlUnknown
                segs.append((text[i:j], ""))
                i = j
            j = ws(i)
            if j < n and text[j] == ".":
                i = j + 1
                continue
            return i, segs

    def value(i):                      # 値を 1 つ飛ばす → 次の位置
        if i >= n:
            raise _TomlUnknown
        if text.startswith('"""', i) or text.startswith("'''", i):
            return multi_line(i, text[i])
        c = text[i] if i < n else ""
        if c in "\"'":
            return one_line(i, c)[1]
        if c == "[":                   # 並び（改行と注釈を含んでよい）
            j = gap(i + 1)
            while j < n and text[j] != "]":
                j = gap(value(j))
                if j < n and text[j] == ",":
                    j = gap(j + 1)
                elif j >= n or text[j] != "]":
                    raise _TomlUnknown
            if j >= n:
                raise _TomlUnknown
            return j + 1
        if c == "{":                   # インラインの表（鍵 = 値 を , で・1.1 の改行・注釈・末尾の , も＝区切りは括弧で決まる）
            j = gap(i + 1)
            while j < n and text[j] != "}":
                j, _segs = key(j)
                j = ws(j)
                if j >= n or text[j] != "=":
                    raise _TomlUnknown
                j = gap(value(ws(j + 1)))
                if j < n and text[j] == ",":
                    j = gap(j + 1)
                elif j >= n or text[j] != "}":
                    raise _TomlUnknown
            if j >= n:
                raise _TomlUnknown
            return j + 1

        def bare(j):                   # 数・真偽・日時の 1 語: 区切りまで（引用・括弧・= が混じれば読めない）
            k = j
            while k < n and text[k] not in " \t\r\n#,]}":
                if text[k] in "\"'[{=":
                    raise _TomlUnknown
                k += 1
            return k

        j = bare(i)
        if j == i:
            raise _TomlUnknown
        # 日時は日付と時刻の間を空白 1 つで書ける（1979-05-27 07:32:00Z）＝時刻の側まで 1 つの値として飛ばす
        if _TOML_DATE.fullmatch(text, i, j) and j + 1 < n and text[j] == " " and _TOML_TIME.match(text, j + 1):
            j = bare(j + 1)
        return j

    def may_hit(seg):                  # 鍵の区切りが対象の鍵に当たりうるか（逃がし文字つきの引用は解かない＝当たりうる）
        name, quote = seg
        return name in keys or (quote == '"' and "\\" in name)

    i = 0
    while True:
        i = gap(i)
        if i >= n:
            return out
        if text[i] == "[":             # 表の見出し（[a.b]・[[a]]）: 先頭が対象に当たりうれば、対象の鍵が表になる
            double = text.startswith("[[", i)
            j, segs = key(i + (2 if double else 1))
            j = ws(j)
            close = "]]" if double else "]"
            if not text.startswith(close, j) or may_hit(segs[0]):
                raise _TomlUnknown
            i, in_table = eol(j + len(close)), True
            continue
        j, segs = key(i)
        j = ws(j)
        if j >= n or text[j] != "=":
            raise _TomlUnknown
        start = ws(j + 1)
        end = value(start)
        i = eol(end)
        if in_table or not may_hit(segs[0]):
            continue
        name, quote = segs[0]
        raw = text[start:end]
        if quote or len(segs) > 1 or name in seen or raw[:3] in ('"""', "'''") or raw[:1] not in ('"', "'") \
                or (raw[:1] == '"' and "\\" in raw):
            raise _TomlUnknown
        seen.add(name)
        out[name] = raw[1:-1]


def _settings_snapshot(kind, home=None):
    """既定のモデルと effort の値だけを控える → {鍵: 値}。読む道筋は子に渡す HOME（home・省略は _launch_home）の下。
    ファイルが無い＝全部 None・読めない／読めたと言い切れない形（UTF-8 でない・JSON の根が辞書でない・値が文字列でも null でもない・
    TOML は _toml_top_strings が断る形）＝None（比べられない）。ほかの鍵（環境変数・許可の規則など）は持たない・書かない・出さない。"""
    keys = _FLAG_KEYS.get(kind)
    if not keys:
        return None
    path = Path(home or _launch_home()) / (".claude/settings.json" if kind == "claude" else ".codex/config.toml")
    try:
        text = _read_small(path, _SETTINGS_MAX).decode("utf-8")
    except FileNotFoundError:
        return dict.fromkeys(keys)
    except (OSError, UnicodeDecodeError):
        return None
    if kind == "claude":
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or any(not (data.get(k) is None or isinstance(data.get(k), str)) for k in keys):
            return None
        return {k: data.get(k) for k in keys}
    try:
        return _toml_top_strings(text, keys)
    except (_TomlUnknown, RecursionError):
        return None


def _flag_ledger_path():
    return DATA / "cli_attest_local.json"


def _flag_ledger_read():
    """台帳 → {道具: {版: {"state", "at", "keys"?}}}（読めない・形が違う＝{}）。行の各欄の型を検める（1 行の壊れで口全体を
    落とさない）: state が verified／blocked 以外の行は無いもの・at は整数（でなければ 0）・keys は文字列の並びの文字列だけ
    （並びでなければ空＝鍵を書かない）。blocked の行は keys が壊れていても blocked のまま（止めた事は消さない）。"""
    try:
        raw = json.loads(_flag_ledger_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError, UnicodeDecodeError):
        return {}
    tools = raw.get("tools") if isinstance(raw, dict) else None
    if not isinstance(tools, dict):
        return {}
    out = {}
    for kind, rows in tools.items():
        if kind not in _FLAG_KEYS or not isinstance(rows, dict):
            continue
        clean = {}
        for version, row in rows.items():
            state = row.get("state") if isinstance(row, dict) else None
            if not isinstance(version, str) or not isinstance(state, str) or state not in ("verified", "blocked"):
                continue
            at, keys = row.get("at"), row.get("keys")
            keys = [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []
            clean[version] = {"state": state, "at": at if type(at) is int else 0, **({"keys": keys} if keys else {})}
        out[kind] = clean
    return out


def _flag_ledger_entry(kind, version):
    entry = _flag_ledger_read().get(kind, {}).get(version or "?")
    return entry if isinstance(entry, dict) and entry.get("state") in ("verified", "blocked") else None


def _flag_ledger_mark(kind, version, state, keys=()):
    """台帳に 1 行（ロックの中で読む→足す→原子的に置き換える・0600・版は新しい FLAG_LEDGER_KEEP 個まで）。
    「旗を止めた」版は「確かめた」で上書きしない（解くのは版が替わるか、使い捨ての環境で確かめ直して書き換えたとき）。"""
    path = _flag_ledger_path()
    try:
        with _file_flock(path):
            tools = _flag_ledger_read()
            rows = tools.get(kind, {})
            key = version or "?"
            if state == "verified" and isinstance(rows.get(key), dict) and rows[key].get("state") == "blocked":
                return False
            rows[key] = {"state": state, "at": int(time.time()), **({"keys": sorted(set(keys))} if keys else {})}
            ages = sorted(rows, key=lambda k: rows[k].get("at", 0) if isinstance(rows[k], dict) else 0)
            for old in ages[:max(0, len(ages) - FLAG_LEDGER_KEEP)]:
                rows.pop(old, None)
            tools[kind] = rows
            office_common.atomic_write_json(path, {"schema": 1, "tools": tools}, 0o600)
        return True
    except OSError:
        return False


def _flag_strict():
    return load_config().get("cliFlagsStrict") is True


def _flag_gate_state(kind, version):
    """その版の門の状態: "blocked"（この常駐の間に止めた＝_FLAG_BLOCKED か、台帳の「旗を止めた」）／"verified"／""（未確認）。"""
    if (kind, version or "?") in _FLAG_BLOCKED:
        return "blocked"
    entry = _flag_ledger_entry(kind, version)
    return entry["state"] if entry else ""


def _flag_gate_open(kind, bin_, launch):
    """旗の門（起動の前）→ (控え, 理由コード)。版は実際に起こす実体から、端末と同じ起動の場（launch の cwd と env）でその場で引く。
    「旗を止めた」版・厳しい形（cliFlagsStrict）で「確かめた」が無い版（版が読めない回を含む）は flag_blocked_version。
    控えは子に渡す HOME（launch の home）の下の設定。"""
    version = _cli_version(kind, bin_, fresh=True, launch=launch)
    state = _flag_gate_state(kind, version)
    if state == "blocked" or (_flag_strict() and (version is None or state != "verified")):
        return None, "flag_blocked_version"
    home = launch["home"]
    return {"kind": kind, "version": version, "home": home, "before": _settings_snapshot(kind, home)}, ""


def _flag_gate_arm(gate, term_id):
    """起こせた旗つきの起動の FLAG_GATE_WAIT 秒後に、控えと今の既定の設定を比べる（裏の 1 本・常駐が落ちたらその回は比べない）。
    term_id＝窓の間の生死を見る端末（アプリの端末の id・生死を答えない置き場は None＝その回は「確かめた」の根拠にしない）。"""
    timer = threading.Timer(FLAG_GATE_WAIT, _flag_gate_finish, args=({**gate, "term": term_id},))
    timer.daemon = True
    timer.start()
    return timer


def _flag_gate_watched(term_id):
    """窓の間ずっと、起こした端末の子が動いていたか（端末が一覧に在り・生きていて・子のプロセスが終わっていない）。"""
    term = office_pty.get(term_id) if term_id else None
    try:
        return bool(term is not None and term.alive and term.proc.poll() is None)
    except (AttributeError, OSError):
        return False


def _gate_value(value):
    """通知・監査・選び口に出す「前の値」（60 字まで・制御文字なし）。"""
    text = L_now("なし", "none") if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return "".join(ch for ch in text if ch.isprintable())[:60]


def _flag_gate_finish(gate):
    """旗の門（起動の後）: 控えと今の既定の設定（同じ HOME の下）を比べ、台帳・監査・通知へ →
    "unknown"（読めたと言い切れない＝比べない）／"blocked"（変わった＝止める・子の生死を問わない）／
    "ended"（変わっていないが、窓の間に子が終わっていた・見張る端末が無い＝「確かめた」の根拠にしない）／"verified"。"""
    kind, version, before = gate.get("kind"), gate.get("version"), gate.get("before")
    after = _settings_snapshot(kind, gate.get("home"))
    rec = {"kind": "term_flag_gate", "ts": int(time.time()), "tool": kind, "version": version or "?"}
    if kind not in _FLAG_KEYS or before is None or after is None:
        office_actions._audit({**rec, "result": "unknown"})
        return "unknown"
    changed = [k for k in _FLAG_KEYS[kind] if before.get(k) != after.get(k)]
    if not changed:
        if not _flag_gate_watched(gate.get("term")):
            office_actions._audit({**rec, "result": "ended"})
            return "ended"
        saved = bool(version) and _flag_ledger_mark(kind, version, "verified")   # 版が読めない回は「確かめた」と書かない
        office_actions._audit({**rec, "result": "verified", "saved": saved})
        return "verified"
    prev = {k: _gate_value(before.get(k)) for k in changed}
    _FLAG_BLOCKED[(kind, version or "?")] = {"keys": changed, "prev": prev}   # 台帳に書けなくても、この常駐の間は止める
    saved = _flag_ledger_mark(kind, version, "blocked", changed)
    office_actions._audit({**rec, "result": "blocked", "keys": changed, "before": prev, "saved": saved})
    label = {"claude": "Claude Code", "codex": "Codex"}[kind]
    keys = L_now("・", ", ").join(f"{k}（{L_now('前', 'was')}: {v}）" for k, v in prev.items())
    lost = "" if saved else L_now("台帳に書けませんでした（この常駐が動いている間だけ止めます・再起動の後はまた指定できます）。",
                                  " The ledger could not be written (paused only until the office restarts).")
    _notify_security(L_now("既定のモデルの設定が変わりました", "Your default model setting changed"),
                     L_now(f"{label} {version or '?'}: {keys}。原因はこの起動とは限りません。この版ではモデルと effort の指定を止めます"
                           f"（指定なしでは開けます）。{lost}",
                           f"{label} {version or '?'}: {keys}. It may not be caused by this launch. Model and effort are paused "
                           f"for this version (you can still start without them).{lost}"))
    return "blocked"


def _flag_gate_view(kind):
    """選び口の札: open（指定できる）／blocked（この版では指定を止めた・変わった鍵の名前と、この常駐の間に止めたなら前の値）／
    strict（厳しい形で、この版は未確認）／none（CLI が無い）。版は控え（CLI_VERSION_TTL 秒）＝起動のときは引き直して判定する。"""
    bin_ = _claude_bin() if kind == "claude" else _codex_bin()
    if not bin_:
        return {"state": "none"}
    version = _cli_version(kind, bin_)
    state = _flag_gate_state(kind, version)
    if state == "blocked":
        memo = _FLAG_BLOCKED.get((kind, version or "?")) or {}
        entry = _flag_ledger_entry(kind, version) or {}
        keys = [k for k in (memo.get("keys") or entry.get("keys") or []) if isinstance(k, str) and k in _FLAG_KEYS[kind]]
        prev = memo.get("prev")
        return {"state": "blocked", "keys": keys, **({"prev": prev} if prev else {})}
    if _flag_strict() and (version is None or state != "verified"):
        return {"state": "strict"}
    return {"state": "open"}


def _cli_attest_versions():
    """開発者が段の関門で確かめた版（server/cli_attest.json）→ {道具: 版}。"""
    try:
        data = json.loads((HERE / "cli_attest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for kind in _FLAG_KEYS:
        v = (data.get(kind) or {}).get("version") if isinstance(data, dict) and isinstance(data.get(kind), dict) else None
        if isinstance(v, str) and _VERSION_OK.fullmatch(v):
            out[kind] = v
    return out


def flag_gate_summary():
    """診断の 1 行の材料（閉じた語と版だけ）: 道具ごとに今の版・台帳の状態・開発で確かめた版・厳しい形か。"""
    attest = _cli_attest_versions()
    out = {"strict": _flag_strict()}
    for kind in ("claude", "codex"):
        bin_ = _claude_bin() if kind == "claude" else _codex_bin()
        version = _cli_version(kind, bin_) if bin_ else None
        state = _flag_gate_state(kind, version) if bin_ else ""
        out[kind] = {"version": version or "", "dev": attest.get(kind, ""),
                     "state": state or ("unchecked" if bin_ else "none")}
    return out


_TERM_ERRORS = {
    "bad_kind": (400, "端末の種類が不正です"),
    "bad_model": (400, "この道具では選べないモデルです"),
    "bad_effort": (400, "このモデルでは選べない effort です"),
    "bad_flag": (400, "使えない起動の指定です（スマホから触る・名前だけ。名前は字・数字・空白・_ - . / : ( ) ・ で 120 字まで）"),
    "skip_permissions": (400, "権限の確認を飛ばす起動はしません"),
    "bad_resume": (400, "続きから開くのはこの口ではありません"),
    "bad_place": (400, "置き場の指定が不正です"),
    "bad_mode": (500, "起動の形が不正です"),
    "bad_session": (500, "会話の id を作れませんでした"),
    "place_unavailable": (409, "その置き場はいま使えません（別の置き場へは替えません）"),
    "flag_blocked_version": (409, "この版ではモデルと effort の指定を止めています（指定なしでは開けます）"),
    "no_project": (404, "プロジェクトが見つかりません（過去に開いたフォルダだけ起こせます）"),
    "no_shell": (500, "ログインシェルが見つかりません"),
    "no_claude": (404, "claude が見つかりません"),
    "no_codex": (404, "codex が見つかりません"),
    "too_many": (429, f"端末は同時に {office_pty.MAX_TERMS} 本までです"),
    "spawn_failed": (500, "端末を起動できませんでした"),
}

# ── R90-D11: 雇う（新しいバックグラウンドセッションを起こす）＝ `claude --bg -n <name> "<prompt>"` ──
# 掟:
#   - cwd は projects_index に在る登録済みプロジェクトだけ（_launch_target_for＝「任意パスは起動できない」不変条件）
#   - argv 固定・shell=False・timeout・start_new_session・最小 env（office_actions と同じ Popen の掟）
#   - ローカル（loopback+CSRF）からのみ。中継からは config remoteHire:true のときだけ（既定 OFF＝
#     新規セッションは承認フックを通らない bypass 設定で起動されうるため、遠隔の既定は閉じる）
#   - 同時に走らせるのは 2 本まで（claude --bg は数秒で返るが、連打で Terminal を溢れさせない）
_HIRE_LOCK = threading.Lock()
_HIRE_ACTIVE = {"n": 0}
HIRE_MAX_ACTIVE = 2
HIRE_TIMEOUT = float(os.environ.get("OFFICE_HIRE_TIMEOUT") or 30)
_CLAUDE_BIN_CANDIDATES = ("~/.npm-global/bin/claude", "~/.local/bin/claude", "/opt/homebrew/bin/claude",
                          "/usr/local/bin/claude", "~/.claude/local/claude")
_HIRE_NAME_RE = re.compile(r"^[A-Za-z0-9 _-]{1,30}$")


def _claude_bin():
    """claude CLI の実体。OFFICE_CLAUDE_BIN（テスト注入口）> PATH > 既知の置き場。無ければ None。"""
    override = os.environ.get("OFFICE_CLAUDE_BIN")
    if override:
        return override if os.access(override, os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    for cand in _CLAUDE_BIN_CANDIDATES:
        c = os.path.expanduser(cand)
        if os.access(c, os.X_OK):
            return c
    return None


def _agents_reader():
    """一覧の読み手（source_claude_bg.read_live・agents_cli）へ渡す実体の道筋と子の環境（R144-M3-S1a）。
    子の環境は _child_env（PATH・HOME・LANG・TERM だけ＝ANTHROPIC_* などの鍵を渡さない＝サブスク枠だけの決まり）。"""
    bin_ = _claude_bin()
    return {"bin_": bin_, "env": _child_env(bin_)}


def _app_pids():
    """アプリの端末の親＝この常駐（場所の札 app_shell）。"""
    return (os.getpid(),)


# R142-S3a: 置き場の地図に、一覧の読み手の材料（実体の道筋と子の環境＝_agents_reader と同じ 1 本）・設定（tmuxBin）・
# アプリの端末の親を渡す。import で照会は起こさない（地図は /api/hosts と［ターミナルを前へ］が呼んだときだけ引く）。
office_hosts.configure(reader=_agents_reader, config=load_config, app_pids=_app_pids)


def hire_session(project_id, prompt, name="", worktree=False, req_id=None, device=""):
    """(ok, msg, extra) を返す。extra.state ∈ denied/busy/done/failed/duplicate。
    device は遠隔（act 封筒）の検証済み端末ID＝監査記録に残す（ローカルは空）。"""
    project_id = str(project_id or "")
    if not re.fullmatch(r"[0-9a-f]{12}", project_id):
        return False, "projectId が不正です", {"state": "denied"}
    prompt = " ".join(str(prompt or "").split())
    if not prompt:
        return False, "何をしてもらうか（指示）が空です", {"state": "denied"}
    if "\x00" in prompt or "\x00" in str(name or ""):
        return False, "使えない文字（NUL）が含まれています", {"state": "denied"}
    if len(prompt) > 4000:
        return False, "指示が長すぎます(4000字まで)", {"state": "denied"}
    name = str(name or "").strip()
    if name and not _HIRE_NAME_RE.match(name):
        return False, "名前は英数字・空白・_- で30字までです", {"state": "denied"}
    target, label = _launch_target_for(project_id)
    if not target:
        return False, "未登録のプロジェクトです（過去に開いたプロジェクトだけ雇えます）", {"state": "denied"}
    req_id = req_id or uuid.uuid4().hex[:16]
    # reqId を原子的に予約（同じ reqId の再配達・並列検証で二重起動しない＝Astra レビュー指摘）
    rec, created = office_actions.reserve_result(req_id, "hire", name or label, device=device)
    if not created:
        return rec["state"] in ("done", "running"), rec["state"], {"state": rec["state"], "reqId": req_id,
                                                                  "bgId": rec.get("bgId", "")}
    with _HIRE_LOCK:
        if _HIRE_ACTIVE["n"] >= HIRE_MAX_ACTIVE:
            office_actions.finish_result(rec, "busy", reason="max-active")
            return False, "いま雇用中です（少し待ってから）", {"state": "busy", "reqId": req_id}
        _HIRE_ACTIVE["n"] += 1
    try:
        fake = os.environ.get("OFFICE_FAKE_HIRE")
        if fake:
            Path(fake).write_text(json.dumps({"cwd": target, "prompt": prompt, "name": name,
                                              "worktree": bool(worktree)}, ensure_ascii=False),
                                  encoding="utf-8")
            bg_id, rc = "fake0001", 0
        else:
            bin_ = _claude_bin()
            if not bin_:
                office_actions.finish_result(rec, "failed", reason="claude-not-found")
                return False, "claude コマンドが見つかりません", {"state": "failed", "reqId": req_id}
            # ★ `--` でオプションを終端してから本文を渡す。これが無いと `--exec=<cmd>` のような本文が
            #   claude のオプション（--exec はシェル実行モード）に化け、`-w` は次の引数を worktree 名として食う
            #   （Astra レビューで実証）。
            argv = [bin_, "--bg"]
            if name:
                argv += ["-n", name]
            if worktree:
                argv += ["-w"]
            argv += ["--", prompt]
            try:
                rc, out, err = _run_child(argv, HIRE_TIMEOUT, cwd=target)
            except subprocess.TimeoutExpired:
                office_actions.finish_result(rec, "failed", reason="timeout")
                return False, "起動が応答しませんでした", {"state": "failed", "reqId": req_id}
            except OSError as e:
                office_actions.finish_result(rec, "failed", reason=str(e)[:80])
                return False, "claude を起動できませんでした", {"state": "failed", "reqId": req_id}
            m = re.search(r"\b([0-9a-f]{8})\b", out + "\n" + err)
            bg_id = m.group(1) if m else ""
        if rc != 0:
            office_actions.finish_result(rec, "failed", exitCode=rc)
            return False, "起動に失敗しました（claude --bg が非0で終了）", {"state": "failed", "reqId": req_id}
        office_actions.finish_result(rec, "done", bgId=bg_id, exitCode=0)
        notify_mac(L_now("🧑‍💼 入社", "🧑‍💼 New hire"), f"{label}: {name or prompt[:40]}")
        return True, L_now("雇いました（入口から出勤します）", "Hired (arriving at the entrance)"), \
            {"state": "done", "reqId": req_id, "bgId": bg_id}
    finally:
        with _HIRE_LOCK:
            _HIRE_ACTIVE["n"] -= 1


def _action_exec(data):
    """R79-10: act-封筒の中身（署名検証は relay_agent 側で完了済み）を実行する。
    (ok, msg, extra) を返す。**必ず1つの終了状態に落ちる**（denied/busy/running/…）。

    掟:
    - 許可リスト（office_recipes.json）に無いものは実行しない。argv/cwd はレシピ側だけが持つ。
    - kind=launch は「登録済みプロジェクトのセッション起動」＝projectId（cwdのsha1[:12]）で
      config のプロジェクトを引き当てる。**遠隔から任意パスは起動できない**。
    - reqId は冪等キー（at-least-once の再配達で二重起動しない）。
    """
    office_actions.NOTIFY = notify_mac      # 実行系の通知はローカル通知に集約
    act = office_actions.parse_action(json.dumps(data.get("action") or data,
                                                 ensure_ascii=False))
    if not act:
        return False, "アクション形式が不正です", {"state": "denied"}
    device = str(data.get("device_id") or "")[:32]
    recipes, _errors = office_actions.load_recipes()
    if act["kind"] == "run":
        state, rec = office_actions.start_action(act, recipes, device=device)
        return state in ("running", "done"), state, {"state": state, "reqId": rec["reqId"],
                                                     "label": rec["label"]}
    if act["kind"] == "hire":
        # R90-D11: 遠隔からの雇用は config remoteHire:true のときだけ（既定 OFF）
        for r in office_actions.results_public(limit=office_actions.RESULT_KEEP):
            if r["reqId"] == act["reqId"]:
                return True, r["state"], {"state": r["state"], "reqId": r["reqId"]}
        if load_config().get("remoteHire") is not True:
            office_actions.register_result(act["reqId"], "hire", act.get("name") or "hire", "denied",
                                           reason="remote-hire-off", device=device)
            return False, "denied", {"state": "denied", "reqId": act["reqId"], "reason": "remote-hire-off"}
        ok, msg, extra = hire_session(act["project"], act["prompt"], act.get("name", ""),
                                      worktree=bool(act.get("worktree")), req_id=act["reqId"], device=device)
        return ok, extra.get("state", "failed"), {**extra, "label": act.get("name") or ""}
    if act["kind"] == "launch":
        # 既知の reqId は再実行しない（Terminalが二重に開く驚きを避ける）
        for r in office_actions.results_public(limit=office_actions.RESULT_KEEP):
            if r["reqId"] == act["reqId"]:
                return True, r["state"], {"state": r["state"], "reqId": r["reqId"]}
        # 引き当ては projects_index（実在する Claude プロジェクトの cwd 一覧）。
        # 「過去に本当に開かれたプロジェクト」だけが対象＝遠隔から任意パスは起動できない。
        target, label = _launch_target_for(act["project"])
        if not target or not Path(target).is_dir():
            rec = office_actions.register_result(act["reqId"], "launch", act["project"],
                                                 "denied", reason="unknown-project",
                                                 device=device)
            notify_mac("📲 遠隔起動 拒否", "未登録プロジェクト")
            return False, "denied", {"state": "denied", "reqId": rec["reqId"]}
        ok = launch_claude(target)
        rec = office_actions.register_result(act["reqId"], "launch", label,
                                             "done" if ok else "failed", device=device)
        notify_mac("📲 遠隔起動", f"{label}: {'起動しました' if ok else '失敗'}")
        return ok, rec["state"], {"state": rec["state"], "reqId": rec["reqId"],
                                  "label": label}
    return False, "未対応のアクションです", {"state": "denied"}


def _notify_security(title, body):
    """R100-0: 許可・登録の通知。テスト／dev（OFFICE_HOME 注入）では鳴らさない（start_watcher と同じ掟）。"""
    if os.environ.get("OFFICE_HOME") and not os.environ.get("OFFICE_FAKE_NOTIFY"):
        return
    notify_mac(title, body)


# R142-S1-0 ①a: Mac で出した許可の通知は、返事を待たせずに裏の 1 本のスレッドで出す（osascript の起動と表示＝数十〜数百 ms を
# 許可の POST の返事に乗せない）。同じ 60 秒の分を 1 通にまとめて音を絞るのは ①b（下の _notify_mac_approval・⚙ で毎回＝1 件 1 行に戻せる）。
# 行き先（偽の通知のファイルか本物か）は呼んだスレッドの今の環境で決めて渡す＝裏で環境を読み直さない（テストが環境を戻した後に
# 本物の通知を鳴らさない）。送る順は受けた順（1 本の待ち行列）。スレッドを起こせないときは今までどおり返事の前に出す（落とさない）。
# 別モデルの見直し（2026-11-20・high）: 待ち行列に上限（NOTIFY_QUEUE_MAX 件）＝裏が osascript に詰まっても遅れとメモリが際限なく伸びない。
# 満杯なら返事の側で空きを NOTIFY_PUT_WAIT 秒まで待ち（受けた順を保つ）、それでも空かなければその場で出す（落とさない・その 1 件だけ順が前後する）。
# 見直し 2 回目（medium）: 待ち行列へ入れる所を直列にする＝先に待っていた要求より後の要求が先に空きを取らない（順番待ちの列 _NOTIFY_WAITERS の
# 先頭だけが入れる・空いたら裏のスレッドが知らせる）。待ちの合計は NOTIFY_PUT_WAIT まで（それを超えたらその場で出す）は変えない。
NOTIFY_QUEUE_MAX = 16
NOTIFY_PUT_WAIT = 1.0
_NOTIFY = {"thread": None, "queue": None}
_NOTIFY_LOCK = threading.Lock()
_NOTIFY_TURN = threading.Condition()
_NOTIFY_WAITERS = collections.deque()


def _notify_security_later(title, body, quiet=False):
    """_notify_security と同じ行き先・同じ 1 件 1 行を、呼び手を待たせずに裏で出す。quiet＝音なし（notify_mac と同じ引数）。"""
    if os.environ.get("OFFICE_HOME") and not os.environ.get("OFFICE_FAKE_NOTIFY"):
        return
    _notify_later((_notify_route(), title, body, quiet))


def _notify_later(item):
    """(行き先, 題, 本文, 音なし) を裏の 1 本の待ち行列へ積む（行き先は呼び手が決めて渡す）。積めなければその場で出す（落とさない）。"""
    with _NOTIFY_LOCK:
        th, q = _NOTIFY["thread"], _NOTIFY["queue"]
        if th is None or not th.is_alive():
            q = queue.Queue(maxsize=NOTIFY_QUEUE_MAX)
            th = threading.Thread(target=_notify_loop, args=(q,), name="office-notify", daemon=True)
            try:
                th.start()
            except RuntimeError:
                th = q = None
            _NOTIFY.update(thread=th, queue=q)
    if q is not None and _notify_enqueue(q, item, NOTIFY_PUT_WAIT):
        return
    _notify_send(*item)


def _notify_enqueue(q, item, wait):
    """受けた順に待ち行列へ入れる。入れるのは順番待ちの列の先頭だけ（後から来た要求は前の要求を追い越さない）。
    wait 秒のうちに入れなければ False（呼び手がその場で出す）。"""
    me = object()
    deadline = time.monotonic() + wait
    with _NOTIFY_TURN:
        _NOTIFY_WAITERS.append(me)
        try:
            while True:
                if _NOTIFY_WAITERS[0] is me:
                    try:
                        q.put_nowait(item)
                        return True
                    except queue.Full:
                        pass
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                _NOTIFY_TURN.wait(left)
        finally:
            _NOTIFY_WAITERS.remove(me)
            _NOTIFY_TURN.notify_all()              # 次の順番の人へ（先頭が替わった・空きが残っているかもしれない）


def _notify_loop(q):
    """裏の 1 本: 受けた順に出す。None は終わりの合図（テストが入れ替えたスレッドを止めるときだけ使う）。"""
    while True:
        item = q.get()
        try:
            if item is None:
                return
            with _NOTIFY_TURN:
                _NOTIFY_TURN.notify_all()          # 1 件取った＝空きができた（順番待ちの先頭へ）
            _notify_send(*item)
        except Exception:                      # noqa: BLE001 - 通知はベストエフォート（裏のスレッドを止めない）
            pass
        finally:
            q.task_done()


def _notify_pending():
    """裏の待ち行列でまだ出していない通知の数（テストと診断用）。"""
    q = _NOTIFY["queue"]
    return q.unfinished_tasks if q is not None else 0


# R142-S1-0 ①b: Mac で出した許可（src="local"・/api/approval/reply の allow）の通知を 60 秒でまとめ、音を絞る。⚙「許可の通知のまとめ」
# （office_config.json の approvalNotifyBatch・既定はまとめる）で毎回（①a のまま＝1 件 1 行・音つき）に戻せる。
#   まとめ: 窓の最初の 1 件はすぐ出す（今までと同じ「✅ Mac で許可」の 1 行）・同じ窓（NOTIFY_BATCH_SEC 秒）の 2 件目からは数えるだけで、
#     窓の終わりに 1 通「✅ Mac で許可 ほか N 件」（道具ごとの件数）＝連続の許可は 1 分に最大 2 通。どの許可も最初の 1 通か終わりの 1 通の
#     どちらかに必ず数える（落とさない・窓のタイマーを起こせなければ窓を開かない＝1 件ごとに出す）。
#   まとめない許可（R142-S1-A2＝数字 1 つで通せるようになった後の手当て）: 危ない段（mac）・判定できなかった段（unjudged）・段の無い掲示
#     （旧 hook・質問・計画の承認）は窓に入れない＝今までどおり 1 件ずつ・すぐ・音つき・掲示の題つき（気づける通知を遅らせない・束に埋めない）。
#   音: まとめる許可（段が remote・review）のうち、画面の入口の印（via）の無い許可だけ。終わりの 1 通は、数えた中に 1 件でもあれば鳴る
#     （音つきの許可を無音にしない）。
# 見せ方だけ: 許可の決定・回答ファイル・監査（hook の decide の行は 1 件ずつ）・allow を出す道には触らない。スマホからの許可（src="remote"・
# office_approve の notify＝_notify_security）はここを通らない＝今までどおり 1 件ごと・音つき（不変条件 7）。
# 行き先は返事の側で決めて窓に持たせる（裏で環境を読み直さない・行き先が変わったら前の窓を先に閉じる）。プロセスが落ちる瞬間の窓の残りは
# 出ない（①a の待ち行列と同じ・hook の decide の行は残る）。
NOTIFY_BATCH_SEC = 60.0
APPROVAL_NOTIFY_KEY = "approvalNotifyBatch"
APPROVAL_NOTIFY_ROUTE = "/api/config/host_approval_notify"   # GET＝今の値・POST {on}＝保存（Origin 必須の接頭辞 /api/config/host_）
_BATCH = {"win": None}
_BATCH_LOCK = threading.Lock()


def approval_notify_batch(config=None):
    """⚙「許可の通知のまとめ」: True＝60 秒でまとめて音を絞る（既定）・False＝毎回（1 件ごと・音つき）。読めなければ既定。"""
    try:
        cfg = config if isinstance(config, dict) else load_config()
    except OSError:
        return True
    return cfg.get(APPROVAL_NOTIFY_KEY) is not False


def set_approval_notify_batch(on):
    """⚙「許可の通知のまとめ」を保存する（真偽だけ）。Origin 必須の POST（/api/config/host_）からだけ呼ぶ。"""
    if not isinstance(on, bool):
        return False, "on must be true/false"
    with _lock, _file_flock(config_file()):
        cf = config_file()
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
        except (OSError, json.JSONDecodeError):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        if not isinstance(cfg, dict):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        cfg[APPROVAL_NOTIFY_KEY] = on
        _write_config(cfg)
    return True, on


# R142-S3a: ［ターミナルを前へ］で tmux の窓まで切り替える（office_hosts の地図＋select-window）は、**既定で切ってある**
# （本人の裁定 2026-11-22: 別モデルの見直しが 2 回とも不合格＝直した後は未見直し・人の tmux の窓を動かす所は「最初は切って入れ、
# 使いながら直す」）。⚙「［ターミナルを前へ］で tmux の窓まで切り替える（試験中）」（office_config.json の tmuxFocus・真のときだけ）で入れる。
# 切ってある間は今までの道だけ（地図も引かない＝tmux への照会 0）。GET /api/hosts（読むだけ）はこの設定に依らない。
TMUX_FOCUS_KEY = "tmuxFocus"
TMUX_FOCUS_ROUTE = "/api/config/host_tmux_focus"   # GET＝今の値・POST {on}＝保存（Origin 必須の接頭辞 /api/config/host_）


def tmux_focus_enabled(config=None):
    """⚙ の tmuxFocus が真のときだけ True（既定・読めない・真偽でない値は False＝切ってある）。"""
    try:
        cfg = config if isinstance(config, dict) else load_config()
    except OSError:
        return False
    return cfg.get(TMUX_FOCUS_KEY) is True


def set_tmux_focus(on):
    """⚙ の tmuxFocus を保存する（真偽だけ）。Origin 必須の POST（/api/config/host_）からだけ呼ぶ。"""
    if not isinstance(on, bool):
        return False, "on must be true/false"
    with _lock, _file_flock(config_file()):
        cf = config_file()
        try:
            cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"projects": {}}
        except (OSError, json.JSONDecodeError):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        if not isinstance(cfg, dict):
            return False, "office_config.json が読めません（壊れている可能性・手動確認を）"
        cfg[TMUX_FOCUS_KEY] = on
        _write_config(cfg)
    return True, on


def _approval_batchable(ask):
    """60 秒の窓にまとめてよい許可か: 段が remote・review の掲示だけ（危ない段・判定できなかった段・段の無い掲示はまとめない）。"""
    return ask.get("level") in ("remote", "review")


def _approval_loud(ask, via):
    """音を鳴らす許可か: 段が remote・review で、画面の入口の印（許可表の via）があるときだけ無音。"""
    return not _approval_batchable(ask) or not (isinstance(via, str) and via in office_funnel.APPROVAL_VIA)


def _notify_mac_approval(ask, via):
    """Mac で出した許可 1 件の通知（返事を待たせない・裏で出す）。via は回答ファイルに写った入口の記号（無ければ None）。"""
    if os.environ.get("OFFICE_HOME") and not os.environ.get("OFFICE_FAKE_NOTIFY"):
        return
    title = L_now("✅ Mac で許可", "✅ Approved on the Mac")
    body = f"{ask['tool']}: {short(ask['title'], 60)}"
    if not approval_notify_batch() or not _approval_batchable(ask):
        # 毎回＝①a のまま／危ない段・判定できなかった段・段の無い掲示＝窓が開いていてもまとめない（どちらも 1 件 1 行・すぐ・音つき）
        return _notify_security_later(title, body)
    route, loud = _notify_route(), _approval_loud(ask, via)
    stale = None
    with _BATCH_LOCK:
        now, win = time.monotonic(), _BATCH["win"]
        if win is not None and not win["done"] and now < win["until"] and win["route"] == route:
            win["items"].append((ask["tool"], loud))             # 同じ窓の 2 件目から＝終わりの 1 通に数える
            return
        if win is not None and not win["done"] and win["route"] != route:
            stale, _BATCH["win"] = win, None                     # 行き先が変わった＝前の窓は今閉じる（下で出す）
        win = {"until": now + NOTIFY_BATCH_SEC, "route": route, "items": [], "done": False}
        timer = threading.Timer(NOTIFY_BATCH_SEC, _approval_batch_flush, args=(win,))
        timer.daemon = True
        try:
            timer.start()
            win["timer"] = timer
            _BATCH["win"] = win
        except RuntimeError:
            _BATCH["win"] = None                                 # 窓を開けない＝次の許可も 1 件ごとに出す（落とさない）
    if stale is not None:
        _approval_batch_flush(stale)
    _notify_later((route, title, body, not loud))


def _approval_batch_body(items):
    """終わりの 1 通の本文: 道具ごとの件数（多い順・4 つまで）。道具の名前だけ（掲示の題・コマンドは入れない）。"""
    counts = {}
    for tool, _loud in items:
        counts[tool] = counts.get(tool, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    text = "・".join(f"{tool or '?'} {n}" for tool, n in ranked[:4])
    return text + ("・…" if len(ranked) > 4 else "")


def _approval_batch_flush(win):
    """窓の終わり（タイマー）: 2 件目からの数を 1 通で出す（無ければ何もしない）。窓は閉じる＝次の許可はまた最初の 1 件としてすぐ出る。"""
    with _BATCH_LOCK:
        if win["done"]:
            return
        win["done"] = True
        items = list(win["items"])
        if _BATCH["win"] is win:
            _BATCH["win"] = None
    if not items:
        return
    loud = any(flag for _tool, flag in items)
    title = L_now(f"✅ Mac で許可 ほか{len(items)}件", f"✅ Approved on the Mac (+{len(items)} more)")
    _notify_later((win["route"], title, _approval_batch_body(items), not loud))


def _approval_batch_stop():
    """開いている窓を今閉じて、数えた分を出す（試験の後始末と診断用・本番では呼ばない）。"""
    with _BATCH_LOCK:
        win = _BATCH["win"]
    if win is not None:
        timer = win.get("timer")
        if timer is not None:
            timer.cancel()
        _approval_batch_flush(win)


def notify_mac(title, body, quiet=False):
    """macOS通知（fail-soft）。OFFICE_FAKE_NOTIFY はテスト注入口（ファイルへ追記）。
    quiet＝音を鳴らさない（R142-S1-0 ①b の許可のまとめと R143-S1a-3 の朝の通知が同じこの 1 つの引数を使う・別名を作らない）。"""
    _notify_send(_notify_route(), title, body, quiet)


def _notify_route():
    """通知の行き先: 偽の通知のファイル（OFFICE_FAKE_NOTIFY）か、None＝本物の macOS の通知。"""
    return os.environ.get("OFFICE_FAKE_NOTIFY") or None


def _notify_plain(text):
    """通知へ渡せない字を落とした文: NUL と、サロゲートの全域（U+D800〜U+DFFF）。
    U+DC80〜U+DCFF は subprocess が ValueError を出さずに生のバイトで渡し（surrogateescape）、osascript が終了 1 で黙って終わる
    （Python 3.9 でも新しい版でも同じ）＝例外で見分ける形では拾えない。偽の通知の UTF-8 の書き込みはどのサロゲートでも断る。"""
    return "".join(c for c in str(text) if c != "\x00" and not 0xD800 <= ord(c) <= 0xDFFF)


_NOTIFY_FIXED = ("（通知の本文に表示できない字がありました。Mac の画面で確かめてください）",
                 "(the notification text had characters that cannot be shown; check on the Mac)")


def _notify_send(route, title, body, quiet=False):
    """通知を 1 件出す（fail-soft）。route は _notify_route() の値・quiet＝音なし。
    別モデルの見直し（2026-11-20・medium）: 渡せない字（_notify_plain）は渡す前にいつも落とす（偽の通知も本物も同じ）＝題は渡せる字だけ・
    本文に渡せない字があれば本文は固定の文。見直し 2 回目: 本物の通知（osascript）が 0 以外で終わったら、固定の文でもう 1 回だけ出す
    （黙って落とさない・繰り返さない＝最大 2 回）。見直し 3 回目: 送る本文を先に決めてから 1 回目を送る＝最初から固定の文だった時も
    0 以外なら出し直す。許可は必ず Mac に見える形で残す。"""
    try:
        title, body = _notify_plain(title) or "AI Office", str(body)
        if _notify_plain(body) != body:
            body = L_now(*_NOTIFY_FIXED)
        if not _notify_once(route, title, body, quiet):
            _notify_once(route, title, L_now(*_NOTIFY_FIXED), quiet)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass                          # 通知はベストエフォート（本流を殺さない）


def _notify_once(route, title, body, quiet=False):
    """1 回だけ出してみる（字は呼び手が落としてから渡す）。→ 出せたら True・本物の通知が 0 以外で終わったら False。
    偽の通知の行は「題<TAB>本文」・音なしの通知だけ末尾に「<TAB>quiet」（音ありの行の形は今までと同じ）。本物は音なしなら sound を付けない。"""
    if route:
        with open(route, "a", encoding="utf-8") as f:
            f.write(f"{title}\t{body}\tquiet\n" if quiet else f"{title}\t{body}\n")
        return True
    script = 'display notification "{}" with title "{}"'.format(
        body.replace("\\", "").replace('"', "'")[:500], title.replace("\\", "").replace('"', "'")[:60])
    done = subprocess.run(["osascript", "-e", script if quiet else script + ' sound name "Glass"'],
                          capture_output=True, timeout=10)
    return done.returncode == 0


def _bot_ask_id(prj):
    """R127: Bot（出勤の口）の行が持つ開いている相談の askId（32 桁）。Bot でない・相談が無い・形が違えば None。"""
    if prj.get("vendor") != "bot" and not _is_bot_session(prj.get("session")):
        return None
    ask = prj.get("ask")
    aid = ask.get("askId") if isinstance(ask, dict) else None
    return aid if isinstance(aid, str) and office_door.ASK_ID_RE.fullmatch(aid) else None


def _attn_key(prj):
    """❗ の鍵＝projectId（無ければ session）。R127: Bot の相談は askId も足す（Bot は 1 体 1 件＝同じ行の 2 件目は
    鍵が変わらず「新しく待ち始めた」にならなかった＝答えた直後に次の相談が来ても鳴らす・数える）。
    セッションの鍵は変えない（続けて出る許可の掲示のたびに鳴らさない・日報の数え方を変えない）。"""
    key = prj.get("projectId") or prj.get("session") or ""
    aid = _bot_ask_id(prj)
    return f"{key}#{aid}" if aid else key


def _quiet_sessions(employees):
    """R128 #4: 消音の Bot（⚙ の Bot パネル＝台帳の muted）の session の集合。Mac の知らせ（新しい ❗・待たせすぎ・朝のまとめ）は
    この Bot の相談では鳴らさない＝**鳴らさないだけ**（行・あなたの番・記録・日報の数には今までどおり出る）。
    Bot の行（session "bot-<id>"・id は valid_id の形）の muted が真偽の True のものだけ（ほかの行に muted が付いていても効かない
    ＝セッションは今までどおり鳴る）。"""
    return frozenset(e["session"] for e in employees or []
                     if isinstance(e, dict) and e.get("muted") is True and office_door.bot_of_session(e.get("session")))


def attention_diff(prev_ids, roster, quiet=frozenset()):
    """❗（質問/承認まち）のエッジ検出。新規に待ち始めたプロジェクトだけ
    [{disp, question, approvalMin}] で返す（R53.2: 通知本文に質問プレビューを載せるため。
    ローカルMacの通知＝transcript自体が手元にある前提なので本文露出はPWA Pushと別基準）。
    R127: 鍵は _attn_key（Bot の相談は askId つき）。
    R128 #4: quiet（_quiet_sessions＝消音の Bot）の相談は知らせ（1 つ目の戻り値）に出さない。鍵の集合（2 つ目）には入れる
    ＝消音を解いた瞬間に、前から開いている相談で鳴らさない（次の新しい相談から鳴る）。"""
    cur, loud = {}, set()
    for prj in roster or []:
        if prj.get("question") or (prj.get("approvalMin") or 0) > 0:
            key = _attn_key(prj)
            cur[key] = {
                "disp": prj.get("disp") or "?",
                "question": prj.get("question") or "",
                "approvalMin": prj.get("approvalMin") or 0,
            }
            if prj.get("session") not in quiet:
                loud.add(key)
    new_ids = [pid for pid in cur if pid not in (prev_ids or set()) and pid in loud]
    return [cur[pid] for pid in new_ids], set(cur)


# R125: 秘書の芽（本人 2026-11-10「秘書の層を小さく試す」）。新しい ❗ の知らせ（attention_diff）と朝夕のまとめでは
# 知らせていなかった 2 つだけを Mac に知らせる: ①エラーで止まった人（利用上限・API エラー・会話の長さの上限）＝止まった直後に 1 回
# ②❗ を長く待たせている人＝NUDGE_WAIT_MIN の段ごとに 1 回。沈黙が既定（朝のまとめと同じ）: 同じ人の同じ段は 2 度鳴らさない・
# 解消したら記憶を消す・最初の 1 回（daemon の起動直後）は今の状態を覚えるだけで鳴らさない。OFFICE_NUDGES=0 で止める。
NUDGE_WAIT_MIN = (15, 60)
NUDGE_ERR_FRESH_SEC = 600            # これより前に止まったエラーは「いま止まった」とは言わない（起動直後・古い残骸）


def _nudge_wait_min(e):
    """待たせている分（ui/core/kind.js の waitMinutes と同じ順: 掲示の分 → approvalMin → 質問なら最後に書いてからの分）。"""
    ask = e.get("ask") if isinstance(e.get("ask"), dict) else {}
    if isinstance(ask.get("min"), (int, float)) and ask["min"] >= 0:
        return int(ask["min"])
    if int(e.get("approvalMin") or 0) > 0:
        return int(e["approvalMin"])
    if e.get("question") or ask.get("kind") == "question":
        return int((e.get("age") or 0) // 60)
    return 0


def secretary_nudges(memory, employees, quiet=frozenset()):
    """→ (新しい記憶, [(題, 本文)])。memory=None は最初の 1 回＝覚えるだけ。純関数（通知は呼び出し側）。
    R128 #4: quiet（_quiet_sessions＝消音の Bot）の分は知らせに出さない。記憶（段）は今までどおり進める＝消音を解いた瞬間に、
    もう過ぎた段（15 分・60 分）で鳴らさない（次の段から鳴る）。"""
    first = memory is None
    memory = dict(memory or {})
    out, alive = [], set()
    err_word = {
        "limit": L_now("利用上限に達して止まりました", "Stopped at the usage limit"),
        "ctx": L_now("会話が長すぎて止まりました（/compact か新しいセッションへ）",
                     "Stopped: the conversation is too long (/compact or a new session)"),
        "api": L_now("API エラーで止まりました（もう一度頼むと続きます）",
                     "Stopped on an API error (ask again to continue)"),
    }
    for e in employees or []:
        sid = e.get("session") or ""
        if not sid or e.get("external"):
            continue
        alive.add(sid)
        name = short(e.get("title") or e.get("aiTitle") or e.get("disp") or "?", 30)
        mem = dict(memory.get(sid) or {})
        err = e.get("err") if isinstance(e.get("err"), dict) else None
        kind = err.get("k") if err and err.get("k") in err_word else None
        if kind and mem.get("err") != kind:
            if not first and int(err.get("ago") or 0) <= NUDGE_ERR_FRESH_SEC and sid not in quiet:
                out.append((f"⚠ {name}", err_word[kind]))
            mem["err"] = kind
        elif not kind:
            mem.pop("err", None)
        waiting = bool(e.get("question") or int(e.get("approvalMin") or 0) > 0 or e.get("ask"))
        if waiting:
            minutes = _nudge_wait_min(e)
            stage = max([m for m in NUDGE_WAIT_MIN if minutes >= m], default=0)
            if stage > int(mem.get("wait") or 0):
                if not first and sid not in quiet:
                    ask = e.get("ask") if isinstance(e.get("ask"), dict) else {}
                    what = (short(e["question"], 80) if e.get("question")
                            else L_now(f"許可を待っています: {ask.get('tool') or '?'}",
                                       f"Waiting for approval: {ask.get('tool') or '?'}"))
                    out.append((L_now(f"⏳ {name} が {minutes}分 待っています", f"⏳ {name} has waited {minutes}m"), what))
                mem["wait"] = stage
        else:
            mem.pop("wait", None)
        if mem:
            memory[sid] = mem
        else:
            memory.pop(sid, None)
    memory = {sid: m for sid, m in memory.items() if sid in alive}
    return memory, out


def _bot_answered(value, now_ts):
    """R127: seen に控えた Bot の相談（{session:"bot-…", askId}）が、人の答えで閉じたか（口の状態の閉じ方＝読むだけ）。"""
    bot_id = office_door.bot_of_session(value.get("session"))
    try:
        return bool(bot_id) and office_door.closed_how(bot_id, value.get("askId"), home=_HOME, now=now_ts) == "answered"
    except Exception:                                     # 口が読めない＝数えない（日報を捏造しない・監視を止めない）
        return False


def _attn_track(seen, roster, now_ts):
    """❗の滞在時間トラッキング。seen に初見epochと質問元sessionを保持し、
    解消した分の待たせ秒リストを返す。日報の「答えた❗・平均待たせ時間」の材料。
    R127: Bot（出勤の口）の相談は askId つきで控え（_attn_key）、消えたときは口が「人が答えた（answered）」と言う分だけ数える
    ＝期限切れ・取り下げ・登録の取り消しは「答えた」に数えない（R126 は Bot を丸ごと数えなかった）。Bot の分は時間軸
    （office_timeline）へは送らない（時間軸は Bot の行を持たない＝R126 の「Bot の稼働を混ぜない」・数え方の続きは R132）。"""
    cur = {}
    for prj in roster or []:
        if not (prj.get("question") or (prj.get("approvalMin") or 0) > 0):
            continue
        aid = _bot_ask_id(prj)
        if aid:
            cur[_attn_key(prj)] = (prj.get("session", ""), aid)
        elif prj.get("vendor") != "bot" and not _is_bot_session(prj.get("session")):
            cur[prj.get("projectId") or prj.get("session") or ""] = (prj.get("session", ""), None)
        # askId の無い Bot の行（手組み・壊れた形）は控えない＝答えたかを口に確かめられないものは数えない
    new_seen = {pid: value for pid, value in (seen or {}).items() if pid in cur}
    for pid, (sid, aid) in cur.items():
        if aid:
            new_seen.setdefault(pid, {"ts": now_ts, "session": sid, "askId": aid})
        else:
            new_seen.setdefault(pid, {"ts": now_ts, "session": sid} if sid else now_ts)
    # Accept the historical timestamp-only values too. With no known owner,
    # the writer resolves the existing ask span instead of using the new lead.
    finished, bots = [], []
    for pid, value in (seen or {}).items():
        if pid in cur:
            continue
        waited = max(0.0, now_ts - (value["ts"] if isinstance(value, dict) else value))
        if isinstance(value, dict) and value.get("askId"):
            if _bot_answered(value, now_ts):
                bots.append(waited)
            continue
        finished.append((pid, value.get("session", "") if isinstance(value, dict) else "", waited))
    resolved = [waited for _, _, waited in finished] + bots
    try:
        timeline = sys.modules.get("office_timeline")
        if timeline is not None:
            for pid, sid, waited in finished:
                timeline.record_ask_resolved(pid, sid, waited, now_ts)
    except Exception:
        pass
    return new_seen, resolved


def _today_answered(day=None):
    """今日解消した❗の数（`_append_daily_stats` が積む日次 stats から）。無ければ 0。"""
    day = day or datetime.now().strftime("%Y-%m-%d")
    try:
        d = json.loads((DAILY_DIR / f"{day}.stats.json").read_text(encoding="utf-8"))
        return int(d.get("answered") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def _append_daily_stats(resolved_secs, day):
    """DAILY_DIR/<day>.stats.json へ応答実績を積む（best-effort・watcherスレッド専用=競合なし）。"""
    if not resolved_secs:
        return
    p = DAILY_DIR / f"{day}.stats.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        d = {}
    d["answered"] = (d.get("answered") or 0) + len(resolved_secs)
    d["totalWaitSec"] = (d.get("totalWaitSec") or 0) + sum(resolved_secs)
    try:
        DAILY_DIR.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def _load_daily_stats(day):
    try:
        digest = office_timeline.digest_json(_HOME, day=day, since=0)
        if digest["available"]:
            totals = digest["totals"]
            return {"answered": totals["asksAnswered"],
                    "totalWaitSec": totals["avgWaitSec"] * totals["asksAnswered"],
                    "medianWaitSec": totals["medianWaitSec"]}
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    try:
        d = json.loads((DAILY_DIR / f"{day}.stats.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _notification_digest(day, since=0, now=None):
    """Optional timeline reader; unavailable days retain the stats-only report."""
    try:
        data = office_timeline.digest_json(_HOME, day=day, since=since, now=now)
        return data if data.get("available") else None
    except Exception:
        return None


def _notification_projects(office, attention=False):
    projects = {}
    for index, row in enumerate(office.get("roster") or office.get("employees") or []):
        if attention and not (row.get("attention") or row.get("ask")
                              or row.get("question") or (row.get("approvalMin") or 0) > 0):
            continue
        projects[row.get("projectId") or row.get("session") or index] = row
    return list(projects.values())


# R143-S1a-3: 08:30 の朝のまとめ（build_morning_report＝tasksDone〔いつも 0〕と /api/seen の since で毎朝鳴っていた）は撤去した。
# 朝の通知はボス（office_boss.tick＝_watch_once の最後）が、最初の発話の少し前に件数だけで出す（何も無ければ鳴らさない・07:00 より前は
# 音なし・消音の Bot の相談は数えない）。日報（18 時）の冒頭にはボスのまとめの文（prose）を足す（_with_boss_prose）。


def _with_boss_prose(md):
    """日報の見出しの次にボスのまとめの文（brief の prose と同じ関数・数と固定の語だけ）を足す。止めている・作れないならそのまま。"""
    try:
        lines = _boss().daily_prose(_BOSS_HOST)
    except Exception:                            # noqa: BLE001 - 日報はボスが無くても出す
        lines = []
    if not lines:
        return md
    head, _sep, rest = md.partition("\n")
    return head + "\n\n" + "\n".join(lines) + "\n" + rest


def _build_digest_report(office, date_label, digest):
    totals = digest["totals"]
    answered = totals.get("asksAnswered", 0)
    wait_min = round(totals.get("medianWaitSec", 0) / 60)
    done = totals.get("tasksDone", 0)
    roster = _notification_projects(office)
    waiting = len(_notification_projects(office, attention=True))
    start = datetime.strptime(date_label, "%Y-%m-%d")
    previous = _notification_digest((start - timedelta(days=1)).strftime("%Y-%m-%d"))
    comparison = ""
    if previous and previous["totals"].get("asksAnswered"):
        minutes = round(previous["totals"].get("medianWaitSec", 0) / 60)
        comparison = L_now(f"・昨日 {minutes}分", f"; yesterday {minutes} min")
    title = L_now("🏢 今日のオフィス", "🏢 Today's office")
    body = L_now(f"{title} — ❗{answered}件に答えた（中央値 {wait_min}分{comparison}）"
                 f" · ✅{done}件 · 稼働 {len(roster)}",
                 f"{title} — Answered ❗{answered} (median {wait_min} min{comparison})"
                 f" · ✅{done} completed · Active {len(roster)}")
    try:
        before = office_timeline.growth_json(_HOME, now=start.timestamp() - 0.000001)["office"]["level"]
        now = office.get("generatedAt") or time.time()
        end = min(now, (start + timedelta(days=1)).timestamp() - 0.000001)
        growth = (office.get("growth") if start.timestamp() <= now <= end else None)
        after = (growth or office_timeline.growth_json(_HOME, now=end))["office"]["level"]
        if after > before:
            body += f" · Lv.{before}→{after}"
    except Exception:
        pass
    if waiting:
        body += L_now(f" · 止まったまま帰る子: {waiting}体", f" · Still waiting at closing: {waiting}")
    lines = [f"# AIオフィス日報 {date_label}", "", body, "",
             f"- 出勤プロジェクト: {len(roster)}", f"- 完了タスク: {done}",
             f"- 答えた❗: {answered} 件（待たせ中央値 {wait_min}分）",
             f"- 稼働時間: {totals.get('activeMin', 0):g}分"]
    return title, body, "\n".join(lines) + "\n"


def build_daily_report(office, date_label):
    """日報。応答実績は digest を優先し、未観測日は従来の stats を読む。"""
    digest = _notification_digest(date_label)
    if digest:
        return _build_digest_report(office, date_label, digest)
    roster = office.get("roster") or []
    hist = office.get("history") or []
    tasks = office.get("tasks") or {}
    done = tasks.get("completed") or 0
    top = max(roster, key=lambda prj: ((prj.get("work") or {}).get("counts") or {})
              .get("completed", 0), default=None)
    lines = [f"# AIオフィス日報 {date_label}", "",
             f"- 出勤プロジェクト: {len(roster)}",
             f"- 完了タスク: {done}",
             f"- 配達した指示: {len(hist)} 件（直近12件枠）"]
    if top and ((top.get("work") or {}).get("counts") or {}).get("completed"):
        lines.append(f"- 最多完了: {top.get('disp')} "
                     f"({top['work']['counts'].get('completed')}件)")
    body = f"完了{done}件 / {len(roster)}プロジェクト稼働"
    # R54: あなたの応答実績（watcherが計測した❗の解消数と平均待たせ時間）
    stats = _load_daily_stats(date_label)
    answered = stats.get("answered") or 0
    if answered:
        if "medianWaitSec" in stats:
            wait_min = round(stats["medianWaitSec"] / 60)
            lines.append(f"- 答えた❗: {answered} 件（待たせ中央値 {wait_min}分）")
        else:
            avg_min = round((stats.get("totalWaitSec") or 0) / answered / 60)
            lines.append(f"- 答えた❗: {answered} 件（平均待たせ {avg_min}分）")
        body += f" / ❗応答{answered}件"
    return "🏢 今日のAIオフィス", body, "\n".join(lines) + "\n"


def _watch_state():
    """_watch_loop が周をまたいで持つ記憶。prev＝❗の鍵・seen＝R54 の❗の滞在時間（projectId→初見epoch＝日報の応答実績）・
    nudge＝R125 秘書の芽（None＝最初の 1 回は覚えるだけ）。朝の通知の済みの印はボスの state.json（R143-S1a-3・常駐を作り直しても残る）。"""
    return {"prev": set(), "seen": {}, "nudge": None}


def _watch_once(st, now_local=None):
    """_watch_loop の 1 周（60 秒ごと）: ❗エッジ検出・秘書の芽（止まった人・待たせすぎ＝R125）・18 時以降の日報・**最後に**ボスの tick
    （R143-S1a-3＝最初の発話の少し前の件数だけの朝の通知・夜の控え・最初の発話の時刻の数え直し）。
    st（_watch_state）は呼び手が持ち回る＝例外で抜けても、そこまでに進めた記憶は残る（1 本のループだった頃と同じ）。
    R128 #4: 消音の Bot（_quiet_sessions）の相談では新しい ❗・待たせすぎ・朝の通知を鳴らさない（記憶には入れる＝解いても古い相談で
    鳴らさない）。テストが 1 周だけ回せる（now_local で時刻を渡す＝朝の通知と日報の時間帯に入らない時刻を選べる）。"""
    office = office_json()
    quiet = _quiet_sessions(office.get("employees"))
    st["seen"], resolved = _attn_track(st["seen"], office.get("roster"), time.time())
    if resolved:
        _append_daily_stats(resolved, datetime.now().strftime("%Y-%m-%d"))
    new_items, st["prev"] = attention_diff(st["prev"], office.get("roster"), quiet)
    if new_items:
        top = new_items[0]
        extra = (L_now(f" ほか{len(new_items) - 1}件",
                       f" (+{len(new_items) - 1} more)")
                 if len(new_items) > 1 else "")
        # 質問はプレビューを載せる＝通知だけで「何を聞かれているか」が分かる
        what = (top["question"][:80] if top["question"]
                else L_now(f"承認まち {top['approvalMin']}分",
                           f"approval wait {top['approvalMin']}m"))
        notify_mac(f"❗ {top['disp']}{extra}", what)
    if os.environ.get("OFFICE_NUDGES", "1") not in ("0", "false"):
        st["nudge"], nudges = secretary_nudges(st["nudge"], office.get("employees"), quiet)
        if nudges:
            title, body = nudges[0]
            if len(nudges) > 1:
                title += L_now(f" ほか{len(nudges) - 1}件", f" (+{len(nudges) - 1} more)")
            notify_mac(title, body)
    now_local = datetime.now() if now_local is None else now_local
    day = now_local.strftime("%Y-%m-%d")
    if now_local.hour >= DAILY_HOUR:
        out = DAILY_DIR / f"{day}.md"
        if not out.exists():
            title, body, md = build_daily_report(office, day)
            DAILY_DIR.mkdir(parents=True, exist_ok=True)
            out.write_text(_with_boss_prose(md), encoding="utf-8")   # R143-S1a-3: 冒頭にボスのまとめの文
            notify_mac(title, body)
    # R143-S1a-3: ボスの tick は**最後**に独立の try/except で（前に置くと、ボスの例外で ❗・日報が毎周飛ぶ）。tick は判断だけ
    # （時刻・止め方・済みの印）＝子を起こさない・AI を呼ばない。ログは固定の理由コードと例外の種類だけ（本文を出さない）
    try:
        _boss().tick(_BOSS_HOST, now_local)
    except Exception as e:                          # noqa: BLE001 - ボスの失敗で見回りを止めない
        print(f"⚠ watch_loop: boss-tick {type(e).__name__}", file=sys.stderr, flush=True)


def _watch_loop():
    """60秒ごとに _watch_once（❗エッジ検出・秘書の芽・18時以降の日報・最後にボスの tick＝朝の通知と夜の控え）。監視は死なない。"""
    st = _watch_state()
    while True:
        time.sleep(60)
        try:
            _watch_once(st)
        except Exception as e:                      # noqa: BLE001 - 監視は死なない
            print(f"⚠ watch_loop: {e}", file=sys.stderr, flush=True)


def start_watcher():
    """常駐時のみ起動。OFFICE_HOME注入（テスト/dev）では通知しない
    （fixtureの❗で本物の通知が鳴る事故を防ぐ）。OFFICE_FAKE_NOTIFY があれば起動。"""
    if os.environ.get("OFFICE_HOME") and not os.environ.get("OFFICE_FAKE_NOTIFY"):
        return
    threading.Thread(target=_watch_loop, daemon=True).start()


# ── R144-M3-S1a: 動いている会話の観測（画面も判定も変えない・数だけ・正本= docs/session-identity.md の 10 節）─────
# 一覧の読み手の本物の照会のたびに数を足し（_identity_observe＝照会したスレッドで速く・CLI を新しく起こさない）、
# 1 分に 1 回まで、その照会と同じころの ps の木と登録簿を裏の 1 本のスレッドで読んで比べる（_identity_tree_obs）。
# 数は 10 分ごとに ~/.claude/office_identity_stats.json（0600・1 時間の行・14 日で削る）へ足し込む。
# 書くのは件数と閉じた記号だけ（本文・パス・コマンド・セッション id を書かない）・office_json と中継には載せない（掟 I8）。
# 常駐の serve の間だけ（main）。OFFICE_IDENTITY=0 で止める。門 G1 は tools/identity_gate.py がこのファイルを読む。
_IDENTITY = {"on": False, "gen": 0, "pending": {}, "last_obs": 0.0, "last_flush": 0.0,
             "prev_mis": frozenset(), "place": {}}
_IDENTITY_LOCK = threading.Lock()
_IDENTITY_Q = queue.Queue(maxsize=4)


def _identity_file():
    return office_identity.stats_path(_HOME)


def _identity_observe(live, sec, data):
    """read_live の本物の照会のあと（照会したスレッドで呼ばれる）。数を足し、木の観測が要る回だけ裏へ渡す。例外を出さない。"""
    try:
        now = time.time()
        interactive = source_claude_bg.interactive_count(data)
        novelty = source_claude_bg.unknown_keys(data)
        with _IDENTITY_LOCK:
            office_identity.fold_query(office_identity.record_for(_IDENTITY["pending"], now), live, sec,
                                       interactive=interactive, novelty=novelty)
            due = (getattr(live, "why", "") in ("", "bad_row")
                   and now - _IDENTITY["last_obs"] >= office_identity.OBS_EVERY)
            if due:
                _IDENTITY["last_obs"] = now
        if due:
            _IDENTITY_Q.put_nowait(live)
    except Exception:                         # noqa: BLE001 - 観測で一覧の読み手（走査）を止めない
        pass


def _identity_tree_obs(live):
    """照会の結果と同じころの ps の木と登録簿を読み、1 回の観測の数を足す（裏のスレッド）。外へ返す物は無い。"""
    tree = source_procs.read_tree(source_procs.TREE_TIMEOUT)
    now = time.time()
    facts, place, mismatch = None, {}, frozenset()
    if tree is not None:
        rows = tuple(getattr(live, "rows", ()) or ())
        registry = source_procs.read_registry(_HOME, [r.pid for r in rows if r.kind == "interactive"])
        with _IDENTITY_LOCK:
            prev = _IDENTITY["prev_mis"]
        facts = office_identity.tree_facts(live, tree, registry, prev, now)
        mismatch = frozenset(facts["reg"] or ())
        app = (os.getpid(),)                  # アプリの端末の親＝この常駐（app_shell の札）
        place = dict(collections.Counter(session_identity.where_label(tree, r.pid, app) for r in rows))
    with _IDENTITY_LOCK:
        office_identity.fold_tree(office_identity.record_for(_IDENTITY["pending"], now), facts)
        if facts is not None:
            _IDENTITY["prev_mis"] = mismatch
            _IDENTITY["place"] = place


def _identity_flush(now, force=False):
    """まだ書いていない数をファイルへ足し込む（FLUSH_EVERY ごと・force で今すぐ）。書けなければメモリへ戻す。"""
    with _IDENTITY_LOCK:
        if not force and now - _IDENTITY["last_flush"] < office_identity.FLUSH_EVERY:
            return False
        pending, _IDENTITY["pending"] = _IDENTITY["pending"], {}
        _IDENTITY["last_flush"] = now
    if not pending:
        return False
    try:
        office_identity.save_add(_identity_file(), pending, now)
        return True
    except OSError:
        with _IDENTITY_LOCK:
            for h, rec in pending.items():
                office_identity.add_into(_IDENTITY["pending"].setdefault(h, office_identity.new_record(h)), rec)
        return False


def _identity_loop(gen):
    while True:
        with _IDENTITY_LOCK:
            if not _IDENTITY["on"] or _IDENTITY["gen"] != gen:
                return
        try:
            live = _IDENTITY_Q.get(timeout=30)
        except queue.Empty:
            live = None
        try:
            if live is not None:
                _identity_tree_obs(live)
            _identity_flush(time.time())
        except Exception as e:                # noqa: BLE001 - 観測は死なない・本文やパスは出さない
            print(f"⚠ identity: {type(e).__name__}", file=sys.stderr, flush=True)


def start_identity():
    """常駐の serve の間だけ観測を始める（OFFICE_IDENTITY=0 で起こさない）。"""
    if os.environ.get("OFFICE_IDENTITY") == "0":
        return False
    with _IDENTITY_LOCK:
        if _IDENTITY["on"]:
            return True
        _IDENTITY["on"] = True
        _IDENTITY["gen"] += 1
        gen = _IDENTITY["gen"]
    source_claude_bg.set_live_observer(_identity_observe)
    threading.Thread(target=_identity_loop, args=(gen,), name="office-identity", daemon=True).start()
    return True


def stop_identity():
    source_claude_bg.set_live_observer(None)
    with _IDENTITY_LOCK:
        was, _IDENTITY["on"] = _IDENTITY["on"], False
    if was:
        try:
            _IDENTITY_Q.put_nowait(None)
        except queue.Full:
            pass
        _identity_flush(time.time(), force=True)


# ── R144-M3-S1c: アプリの端末の会話の結び（表示・正本= docs/session-identity.md 13 節）──────────────────────────
# /clear は同じ pid のまま sessionId だけが替わる（F3）＝端末の session を一覧（claude agents --json）の pid の行で結び直す。
# 掟: 生きたアプリの Claude 端末が 1 本以上あるときだけ・TERM_LINK_EVERY 秒に 1 回まで・裏の 1 本（0 本なら照会 0 回）。読み手は
# read_live の 1 本（_agents_reader の実体と最小の環境・新しい照会）。書くのは正の観測だけ（session_identity.link_for_term が sid を
# 返した端末を office_pty.relink＝子が照会の前後で生きている・pid が同じ）。照会の失敗・行なし・形違いでは何も書かない（I3・R2-4）。
# 時刻・cwd・名前の近さで結ばない（I1）。結びの状態は端末のメモリだけ（/api/term/list の linkState・identityAgeSec）・office_json と
# 中継に載せない（I8）。常駐の serve の間だけ（main）・OFFICE_AGENTS_CLI=0 なら照会は disabled＝何も書かない。
TERM_LINK_EVERY = 4.0             # 表示の結びの照会の間（3.1.5「4 秒に 1 回まで」）
TERM_LINK_TIMEOUT = 3.0           # 表示の照会の上限（3.1.3「裏で 1 本・上限 3 秒」）
_TERM_LINK = {"on": False, "gen": 0}
_TERM_LINK_LOCK = threading.Lock()


def term_link_once(now=None):
    """アプリの Claude 端末の会話の結びを 1 回だけ取り直す → 書き換えた端末の数。例外を外へ出さない側の呼び手（_term_link_loop）が包む。
    1) 結ぶ端末（linked・子が生きている＝挟み撃ちの前側）の控え（最後に結んだ行の pid＝書き手を含む）→ 0 本なら照会しない
    2) 一覧を 1 回（新しい照会・single-flight）
    3) 端末ごとに link_row_for_term（端末の子の pid の完全一致を先に）→ 行が無く、書き手が端末の子そのものでない（まだ結んでいない
       ・包みの中の claude と結んだ）端末だけ、この端末の中の pid（owned_pids＝ps -t・掟 8）を足してもう 1 回（まだ結んでいない端末は
       中で一意の行・結んだ端末は書き手の行が今もこの端末の中に居るときだけ）
    4) office_pty.relink（子が生きていて pid が同じときだけ書く＝後ろ側・行の pid を書き手として覚える・行が無い回は何も書き換えない）"""
    views = [session_identity.TermView(v["id"], v["kind"], v["pid"], v["alive"], v["session"], frozenset(), v["writer"])
             for v in office_pty.link_views() if v["kind"] in session_identity.LINK_KINDS]
    if not views:
        return 0
    reader = _agents_reader()
    live = source_claude_bg.read_live(reader["bin_"], reader["env"], timeout=TERM_LINK_TIMEOUT)
    stamp = time.monotonic() if now is None else now
    wrote = 0
    for view in views:
        row = session_identity.link_row_for_term(view, live)
        if row is None and view.writer != view.pid and live.ok:
            view = view._replace(owned=office_pty.owned_pids(view.id))
            row = session_identity.link_row_for_term(view, live)
        wrote += bool(office_pty.relink(view.id, view.pid, row.sid if row else None, stamp, row.pid if row else None))
    return wrote


def _term_link_loop(gen):
    while True:
        with _TERM_LINK_LOCK:
            if not _TERM_LINK["on"] or _TERM_LINK["gen"] != gen:
                return
        started = time.monotonic()
        try:
            term_link_once()
        except Exception as e:                # noqa: BLE001 - 結びは表示だけ＝落ちても次の回で取り直す・本文やパスは出さない
            print(f"⚠ term_link: {type(e).__name__}", file=sys.stderr, flush=True)
        time.sleep(max(0.0, TERM_LINK_EVERY - (time.monotonic() - started)))


def start_term_link():
    """常駐の serve の間だけ、端末の会話の結びの裏の 1 本を始める。"""
    with _TERM_LINK_LOCK:
        if _TERM_LINK["on"]:
            return False
        _TERM_LINK["on"] = True
        _TERM_LINK["gen"] += 1
        gen = _TERM_LINK["gen"]
    threading.Thread(target=_term_link_loop, args=(gen,), name="office-term-link", daemon=True).start()
    return True


def stop_term_link():
    with _TERM_LINK_LOCK:
        _TERM_LINK["on"] = False


# ── R144-M3-S2b-1: 場所の札（判定・読み取りだけ・正本= docs/session-identity.md 14 節・計画 3.1.8・3.4.2）─────────────────
# GET /api/term/verdict?kind=claude|codex&session=<会話の id> → {answer, action, termId, where, status, reason, ageSec}。
# 掟: 判定は要求のたびに取り直す（I7＝一覧は newer_than＝要求の時刻・地図も同じ・控えの使い回しをしない）・書く操作は無い
# （外の pid へ signal を送らない・tmux へキーを送らない・設定を書かない）・pid・argv・cwd・地図の鍵を返さない（会話の鍵は
# サーバーの pid を含む＝host も返さない）・office_json と中継に載せない（I8）・loopback＋X-Office-Local（do_GET の門）。
# S2b-1 の action はいつも none（続きから開く resume は S2b-2・開き直す replace と分岐 fork は S3）。here の端末は照会の後にもう一度
# 生きていて pid が同じかを見る（挟み撃ちの後ろ側・崩れたら unknown/query）。
TERM_VERDICT_TIMEOUT = 3.0        # 判定の一覧の照会の上限（3.1.3「agents 3 秒」）
_VERDICT_SID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_VERDICT_QUERY = ("kind", "session")


def _verdict_views():
    """判定の端末の控え（生きている全種類の端末・照会の前）。中の pid（ps -t）は master を握っていて子が生きている間だけ（掟 8）。"""
    return tuple(session_identity.TermView(v["id"], v["kind"], v["pid"], v["alive"], v["session"],
                                           office_pty.owned_pids(v["id"]), v["writer"])
                 for v in office_pty.term_views())


def _verdict_age(*observations):
    """答えの古さ（秒・整数）＝使った観測のうち一番古い照会の開始（monotonic）から今まで。観測が無ければ 0。"""
    starts = [x for x in (getattr(o, "at", None) for o in observations)
              if isinstance(x, (int, float)) and not isinstance(x, bool)]
    return max(0, int(time.monotonic() - min(starts))) if starts else 0


def term_verdict(kind, session):
    """GET /api/term/verdict の本体 → (HTTP の番号, 本文)。読み取りだけ（docs/session-identity.md 14 節）。
    Claude: 一覧（read_live・newer_than＝要求の時刻）・ps の木・生きた登録簿・裏のセッション・置き場の地図（snapshot・同じ newer_than）・
    閉じている途中の会話・アプリの端末の控え → session_identity.verdict。Codex: 書き手の印（read_locks）・ps の木・端末の控え。"""
    if kind not in ("claude", "codex"):
        return 400, {"ok": False, "error": "bad_kind"}
    if not isinstance(session, str) or not _VERDICT_SID_RE.match(session):
        return 400, {"ok": False, "error": "bad_session"}
    t0 = time.monotonic()
    views = _verdict_views()
    live = locks = hosts = registry = bg = None
    if kind == "claude":
        reader = _agents_reader()
        live = source_claude_bg.read_live(reader["bin_"], reader["env"], timeout=TERM_VERDICT_TIMEOUT, newer_than=t0)
    else:
        locks = source_codex.read_locks(_HOME, [session_identity._thread_of(session)])
    tree = source_procs.read_tree(source_procs.TREE_TIMEOUT)
    if kind == "claude":
        registry = source_procs.read_registry_live(_HOME, tree)
        bg = source_claude_bg.bg_live_sids(_HOME, tree, time.time())
        hosts = office_hosts.snapshot(newer_than=t0)
    got = session_identity.verdict(kind, session, live=live, locks=locks, terms=views, tree=tree, registry=registry,
                                   bg=bg, hosts=hosts, stopping=office_pty.stopping_sessions(), now=time.time())
    if got.answer == "here":
        before = next((v.pid for v in views if v.id == got.term), None)
        after = next((v["pid"] for v in office_pty.term_views() if v["id"] == got.term), None)
        if before is None or after != before:      # 照会の間に端末の子が終わった・替わった＝確かめられない
            got = session_identity.Verdict("unknown", None, None, "", "", "query")
    return 200, {"answer": got.answer, "action": "none",
                 "termId": got.term if got.answer == "here" else None,
                 "where": got.where if got.answer == "elsewhere" else "",
                 "status": got.status if got.answer in ("here", "hosted", "elsewhere") else "",
                 "reason": got.reason if got.answer == "unknown" else "",
                 "ageSec": _verdict_age(live, locks, hosts)}


def term_verdict_query(raw_query):
    """GET /api/term/verdict のクエリ → (HTTP の番号, 本文)。鍵は kind・session の 2 つだけ（それぞれ 1 回・空でない・128 字まで）。"""
    qs = parse_qs(raw_query, keep_blank_values=True)
    if set(qs) != set(_VERDICT_QUERY) or any(len(v) != 1 or not v[0] or len(v[0]) > 128 for v in qs.values()):
        return 400, {"ok": False, "error": "bad_query"}
    try:
        return term_verdict(qs["kind"][0], qs["session"][0])
    except Exception as e:                         # noqa: BLE001 - 判定の失敗は値で返す（本文・パスは出さない）
        print(f"⚠ term_verdict: {type(e).__name__}", file=sys.stderr, flush=True)
        return 200, {"answer": "unknown", "action": "none", "termId": None, "where": "", "status": "",
                     "reason": "query", "ageSec": 0}


def identity_summary(now=None):
    """診断の識別の 1 行の材料（ファイルの行＋まだ書いていない数＋直近の観測の場所）。数と閉じた鍵だけ。"""
    now = time.time() if now is None else now
    with _IDENTITY_LOCK:
        pending = copy.deepcopy(_IDENTITY["pending"])
        place = dict(_IDENTITY["place"])
        on = _IDENTITY["on"]
    records = office_identity.combine(office_identity.load(_identity_file()), pending)
    summ = office_identity.summary(records, now)
    summ["place"] = place
    summ["observing"] = on
    return summ


def main():
    global _SWR, _ASYNC_RES
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--dump", action="store_true", help="スキャン結果JSONを出力して終了（デバッグ用）")
    args = ap.parse_args()
    if args.dump:
        print(json.dumps(scan_office(), ensure_ascii=False, indent=1))
        return
    _install_ts_logging("office.daemon.log")
    # ポート衝突は数回リトライしてから非ゼロ終了（launchd KeepAlive 下では即時無限ループに
    # なるのを Throttle と合わせて緩和しつつ、原因をログに1行残す）
    srv = None
    for attempt in range(3):
        try:
            srv = _OfficeHTTPServer(("127.0.0.1", args.port), Handler)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            print(f"⚠ ポート{args.port}が使用中 ({attempt + 1}/3)・2秒待って再試行", file=sys.stderr, flush=True)
            time.sleep(2)
    if srv is None:
        print(f"✗ ポート{args.port}が使用中のまま起動できません。dev起動が残っていれば "
              "`officectl.sh stop`、常駐(launchd)と衝突なら `launchctl bootout` を確認してください",
              file=sys.stderr, flush=True)
        sys.exit(1)
    print(f"🏢 AIオフィス起動: http://localhost:{args.port}  (Ctrl+Cで停止)")
    # R142-S1-0 ②: 画面の計器の古い行の掃除は、ポートを取れた常駐が serve を始める前に 1 回だけ（失敗しても起動は止めない・次の起動でまた試す）
    office_funnel.prune(_HOME)
    events_enabled = office_events is not None and os.environ.get("OFFICE_EVENTS") != "0"
    timeline = None
    try:
        # R115-S1: serve の間だけ、走査を request thread の外へ（SWR）。S3: res の更新（外部 HTTPS）も裏へ（_ASYNC_RES）。
        # 下の finally で戻す（main() を呼ぶテストへ旗を残さない）。--dump・relay_agent・tests は同期のまま
        _SWR = _ASYNC_RES = True
        if os.environ.get("OFFICE_TIMELINE") != "0":
            try:
                timeline = importlib.import_module("office_timeline")
                timeline.start(_HOME)
            except Exception:
                timeline = None
        if events_enabled:
            office_events.start(_HOME, on_change=lambda kind: _invalidate_cache())
        start_watcher()
        start_identity()                       # R144-M3-S1a: 動いている会話の観測（数だけ・画面も判定も変えない）
        start_term_link()                      # R144-M3-S1c: アプリの Claude 端末の会話の結び（/clear の追従・正の観測だけ）
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n退勤しました。")
    finally:
        _SWR = _ASYNC_RES = False
        stop_term_link()
        stop_identity()
        if events_enabled:
            office_events.stop()
        if timeline is not None:
            timeline.stop()


if __name__ == "__main__":
    main()
