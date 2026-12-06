#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""transcript / jobs / codex / events / codex_rollout を匿名化して tests/fixtures/ 用に切り出す。

既定の transcript は従来どおり <実jsonl> <出力名.jsonl> [行数=12]。
jobs は state.json の許可キーだけ、codex は OFFICE_HOME（既定: ~）の
sqlite を read-only で読み本文列を取得しない。events は末尾行の sid を置換する。
--limit は codex で既定5スレッド、transcript / events で既定12行。
出力先は順に fixtures/、fixtures/claude_bg/、fixtures/codex/、fixtures/events/。
codex_rollout（R113-B）は実 rollout の窓を fixtures/codex_rollout/ へ（本文は先頭十数字＋長さ・id は固定ダミー・
パスは basename・実の日時は持ち込まない）。切り出した後は必ず grep と目視・ng_check を通してから保存する。
live（R144-M3-S0a）は tools/probe_cli.py --capture の生の採取（一覧・ps の木・登録簿・印の lsof・自己申告）を
fixtures/live/ へ。匿名化はこの 1 本だけが行う（規則の正本= docs/session-identity.md）。書き出す前に、元の値
（ホーム・ユーザー名・ホスト名・sid・cwd・名前・捨てた引数）が 1 つでも残っていないかを数え、残れば書かない。
同じ回の確かめた事実（採取の attest.json）もフィクスチャと対で書く（既定は server/cli_attest.json）。attest.json の無い採取・
置けない値のある attest・採取から数え直した数と合わない attest は断る（フィクスチャも書かない）。
書き出しが全部済んだら、生の採取（採取先）はその場で消す（生の採取だと分かるときだけ＝discard_raw・--keep-raw で残す・
断った回は残す＝規則を直して同じ採取で撮り直す）。
禁止語リストの検査はリストの語しか見ない＝私的な名前は tests/test_private_terms.py と目視で見る。
"""
import argparse
import calendar
import datetime
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

# 実行例（既存の位置引数もそのまま使える）:
# python3 tools/capture_fixture.py session.jsonl working.jsonl 12
# python3 tools/capture_fixture.py --kind jobs state.json working
# python3 tools/capture_fixture.py --kind codex recent --limit 2
# python3 tools/capture_fixture.py --kind events hooks.jsonl recent --limit 3
# python3 tools/capture_fixture.py --kind codex_rollout rollout-x.jsonl exec_custom_tool_call --limit 90
# python3 tools/capture_fixture.py --kind live <tools/probe_cli.py --capture の採取先> [--out tests/fixtures/live] [--attest-out PATH] [--keep-raw]

KEEP_INPUT_KEYS = {"file_path", "command", "description", "pattern", "skill",
                   "prompt", "url", "questions"}
JOB_KEYS = {"state", "detail", "tempo", "inFlight", "fan", "tokens", "name", "nameSource",
            "sessionId", "resumeSessionId", "linkScanPath", "cwd", "template", "createdAt",
            "updatedAt", "daemonShort", "cliVersion"}
EVENT_KEYS = {"v", "ts", "ev", "sid", "cwdh", "tool", "tgt", "kind", "nt", "sub",
              "task", "tsub", "ok", "src", "plen"}


def redact_text(s, n=24):
    s = re.sub(r"\s+", " ", str(s)).strip()[:n]
    return f"REDACTED({len(s)}): {s[:12]}…"


def redact(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "text":
                out[k] = redact_text(v)
            elif k in ("file_path", "url"):
                out[k] = "/tmp/redacted" + Path(str(v)).suffix
            elif k in ("command", "prompt", "description", "pattern"):
                out[k] = redact_text(v)
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    return obj


def capture_transcript(src, name, n):
    out_lines = []
    for ln in src.read_text(errors="ignore").splitlines()[-n:]:
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        # R85-1: custom-title（/rename名）は状態ブロック行だが parse_session が読むので保存する。
        # 名前そのものは機微になりうるため伏せ字化（構造だけ残す）。
        if d.get("type") == "custom-title":
            out_lines.append(json.dumps(
                {"type": "custom-title",
                 "customTitle": redact_text(d.get("customTitle", "")),
                 "sessionId": "sess-aaaa1111"}, ensure_ascii=False))
            continue
        # R86-F: permission-mode は❗判定の一次情報＝落とすと今後のフィクスチャが全部
        # 「モード不明」になり、誤検知の番人が静かに無意味化する（フィクスチャ第一則の穴）。
        if d.get("type") == "permission-mode":
            out_lines.append(json.dumps(
                {"type": "permission-mode",
                 "permissionMode": d.get("permissionMode", ""),
                 "sessionId": "sess-aaaa1111"}, ensure_ascii=False))
            continue
        if d.get("type") not in ("user", "assistant"):
            continue
        slim = {"type": d["type"], "cwd": "/Users/test/demo-project", "gitBranch": "main"}
        msg = d.get("message") or {}
        c = msg.get("content")
        if isinstance(c, str):
            slim["message"] = {"role": msg.get("role", "user"), "content": redact_text(c)}
        else:
            slim["message"] = {"role": msg.get("role", ""), "content": redact(c)}
        out_lines.append(json.dumps(slim, ensure_ascii=False))
    out = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / name
    out.write_text("\n".join(out_lines))
    print(f"✓ {out} ({len(out_lines)}行・匿名化済み)")


def capture_jobs(src):
    data = json.loads(src.read_text(encoding="utf-8"))
    slim = {k: v for k, v in data.items() if k in JOB_KEYS}
    for key in ("detail", "name"):
        if key in slim:
            slim[key] = redact_text(slim[key])
    for key, value in (("cwd", "/Users/test/demo/project"),
                       ("linkScanPath", "/tmp/redacted/sess-fixture.jsonl")):
        if key in slim:
            slim[key] = value
    if isinstance(slim.get("inFlight"), dict):
        slim["inFlight"] = {k: v for k, v in slim["inFlight"].items()
                            if k in {"tasks", "queued", "kinds", "drainableMonitors"}}
    if "fan" in slim:
        slim["fan"] = [{k: v for k, v in item.items() if k in {"kind", "startedAt", "doneAt"}}
                       for item in (slim["fan"] or []) if isinstance(item, dict)]
    return slim


def capture_codex(home, limit):
    # 列名を明記し、本文列や item_json / error_json はDBから取得しない。
    with closing(sqlite3.connect(
            (home / ".codex/state_5.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        threads = [dict(row) for row in db.execute("""
            SELECT id, rollout_path, created_at, updated_at, source, model_provider, cwd,
                   sandbox_policy, approval_mode, tokens_used, has_user_event, archived,
                   git_branch, agent_nickname, agent_role, model, name, is_pinned
            FROM threads ORDER BY updated_at DESC, id LIMIT ?
        """, (limit,))]
        ids = [row["id"] for row in threads]
        if not ids:
            return {"threads": [], "thread_spawn_edges": [], "thread_turns": [], "thread_items": []}
        marks = ",".join("?" for _ in ids)
        edges = [dict(row) for row in db.execute(f"""
            SELECT parent_thread_id, child_thread_id, status FROM thread_spawn_edges
            WHERE parent_thread_id IN ({marks}) OR child_thread_id IN ({marks})
            ORDER BY parent_thread_id, child_thread_id
        """, ids + ids)]
    for i, thread in enumerate(threads, 1):
        thread["cwd"] = "/Users/test/demo/project"
        thread["rollout_path"] = f"/tmp/redacted/rollout-{i}.jsonl"
    with closing(sqlite3.connect(
            (home / ".codex/thread_history_1.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        turns = [dict(row) for row in db.execute(f"""
            SELECT thread_id, turn_id, rollout_ordinal, status, started_at, completed_at,
                   duration_ms, first_user_item_id, final_agent_item_id
            FROM thread_turns WHERE thread_id IN ({marks})
            ORDER BY thread_id, rollout_ordinal, turn_id
        """, ids)]
        items = [dict(row) for row in db.execute(f"""
            SELECT thread_id, turn_id, item_id, rollout_ordinal, created_at_ms,
                   item_type, updated_at_ordinal
            FROM thread_items WHERE thread_id IN ({marks})
            ORDER BY thread_id, rollout_ordinal, item_id
        """, ids)]
    for item in items:
        item["item_json"] = json.dumps({"type": item["item_type"]}, ensure_ascii=False)
    return {"threads": threads, "thread_spawn_edges": edges,
            "thread_turns": turns, "thread_items": items}


def capture_events(src, limit):
    sessions = {}
    lines = []
    for line in src.read_text(encoding="utf-8").splitlines()[-limit:]:
        event = json.loads(line)
        sid = event["sid"]
        if sid not in sessions:
            sessions[sid] = f"sess-fixture-{len(sessions) + 1}"
        # 将来フィールドが増えても prompt / command / tool_response は持ち込まない。
        slim = {k: v for k, v in event.items() if k in EVENT_KEYS}
        slim["sid"] = sessions[sid]
        lines.append(json.dumps(slim, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


# ── R113-B: Codex の rollout（会話の行）。本文は「先頭十数字＋長さ」・id は固定ダミー・パスは basename ──────────
# 形は docs/codex-rollout-format.md。キーで扱いを決め、知らないキーの文字列も既定で縮める（漏れの既定は「縮める」）。
CODEX_ID_KEYS = {"id", "call_id", "turn_id", "thread_id", "session_id", "client_id", "process_id",
                 "agent_thread_id", "parent_thread_id", "root_turn_id", "response_id", "forked_from_id",
                 "threadId", "compaction_response_id", "window_id", "first_window_id", "previous_window_id",
                 "linkId", "connectorId", "pluginId", "hostId", "cell_id", "target", "author", "recipient"}
CODEX_KEEP_KEYS = {"type", "role", "status", "name", "phase", "cli_version", "originator", "model_provider",
                   "model", "effort", "server", "tool", "namespace", "reason", "history_mode", "kind",
                   "collaboration_mode_kind", "approval_policy", "source"}
CODEX_PATH_KEYS = {"path", "file_path", "savedPath", "move_path", "agent_path"}
CODEX_DIR_KEYS = {"cwd", "workdir"}
# 大きい・会話の行に要らない・パスや環境を抱える部分は丸ごと落とす（変換は使わない）
CODEX_DROP_KEYS = {"base_instructions", "git", "dynamic_tools", "internal_chat_message_metadata_passthrough",
                   "text_elements", "rate_limits", "info", "replacement_history", "replacement_history_metadata",
                   "retained_context", "resume_metadata", "guardian_history", "latest_token_usage_record",
                   "_meta", "sandbox_policy", "file_system_sandbox_policy", "permission_profile",
                   "active_permission_profile", "workspace_roots", "formatted_output", "parsed_cmd",
                   "memory_citation", "image_url", "result_url", "comp_hash", "personality", "timezone",
                   "current_date", "collaboration_mode", "thread_settings", "goal", "usage",
                   "thread_token_usage", "turn_token_usage", "action", "query", "revised_prompt"}
# 会話の行に関係しない上の階層の型＝payload は空にして型だけ残す（「知らない型は無視」の門に使う）
CODEX_EMPTY_TYPES = {"world_state", "token_usage_record", "inter_agent_communication_metadata", "realtime_item"}
CODEX_TIME_KEYS = {"started_at", "completed_at", "created_at", "updated_at", "archived_at"}
CODEX_TIME_MS_KEYS = {k + "_ms" for k in CODEX_TIME_KEYS}
CODEX_EPOCH = 1767225600                                   # 2026-01-01T00:00:00Z（実の日時の代わり）
CODEX_NOISE = {("event_msg", "token_count"), ("token_usage_record", None), ("world_state", None),
               ("turn_context", None), ("event_msg", "thread_settings_applied"),
               ("inter_agent_communication_metadata", None)}
_TAG_RE = re.compile(r"^<(/?[A-Za-z_][A-Za-z0-9_-]{0,40})")


class CodexRedactor:
    """1 本の rollout を通して同じ id には同じダミーを振る（道具と結果の印・写しの判定が切り出し後も成り立つ）。"""

    def __init__(self, home=None):
        home = str(home or Path.home())
        self.home = home.rstrip("/")
        self.user = Path(self.home).name
        self.ids = {}

    def dehome(self, s):
        s = str(s).replace(self.home, "/Users/test")
        return s.replace(self.user, "test") if len(self.user) >= 3 else s

    def dummy(self, key, v):
        if not isinstance(v, str) or not v:
            return v
        if v not in self.ids:
            prefix = {"call_id": "call", "turn_id": "turn", "root_turn_id": "turn"}.get(key, "id")
            self.ids[v] = "%s-%04d" % (prefix, len(self.ids) + 1)
        return self.ids[v]

    def text(self, s):
        """本文 → 「先頭 12 字＋長さ」（長さは縮める前の実の字数）。"""
        t = re.sub(r"\s+", " ", self.dehome(s)).strip()
        if t.startswith("gAAAA"):                          # 暗号化された本文（encrypted_content 等）は頭も残さない
            return "gAAAA-REDACTED"
        return f"REDACTED({len(t)}): {t[:12]}…"

    def argv(self, v):
        """[シェル, -lc, 本文] の形は シェルの basename とフラグを残し本文だけ縮める（変換が本文を取り出せるように）。"""
        return [Path(str(x)).name if i == 0 else (str(x) if i == 1 and str(x).startswith("-") else self.text(x))
                for i, x in enumerate(v)]

    def msg_text(self, s):
        """message の本文。変換が見る印（`<タグ` の注入・AGENTS.md）だけは頭に残す（本文は縮める）。"""
        t = self.dehome(s).strip()
        m = _TAG_RE.match(t)
        if m:
            return "<%s> REDACTED(%d)" % (m.group(1), len(t))
        if t.startswith("# AGENTS.md instructions"):
            return "# AGENTS.md instructions REDACTED(%d)" % len(t)
        return self.text(t)

    def lines_of(self, body, cap=200):
        """複数行の本文 → 行数を保った伏せ字（cap 行まで・書き込みの行数の検算用）。"""
        body = str(body)
        n = min(len(body.rstrip("\n").split("\n")) if body.strip("\n") else 0, cap)
        return "\n".join("REDACTED" for _ in range(n)) + ("\n" if n and body.endswith("\n") else "")

    def diff(self, unified, cap=400):
        """unified diff → 構造（@@ の見出し・+/-/空白の記号・行数）を保ち、本文だけ伏せる（cap 行まで）。"""
        out = []
        for line in str(unified).split("\n")[:cap]:
            if line.startswith("@@"):
                out.append(line.split("@@", 2)[1].join(("@@", "@@")) if line.count("@@") >= 2 else "@@")
            elif line[:1] in ("+", "-", " ") and not line.startswith(("+++", "---")):
                out.append(line[:1] + "REDACTED")
            elif line.startswith("\\"):
                out.append(line)
            elif not line:
                out.append("")
        return "\n".join(out)

    def patch(self, text):
        """apply_patch の本文 → 見出し（*** … File: basename）と記号だけ残す。"""
        out = []
        for line in self.dehome(text).split("\n"):
            m = re.match(r"^\*\*\* (Add|Update|Delete) File: (.+)$", line)
            if m:
                out.append("*** %s File: %s" % (m.group(1), Path(m.group(2).strip()).name))
            elif line.startswith("*** "):
                out.append(line.split(":", 1)[0] if ":" in line else line)
            elif line.startswith("@@"):
                out.append("@@")
            elif line[:1] in ("+", "-", " "):
                out.append(line[:1] + "REDACTED")
        return "\n".join(out)

    def value(self, v, key=None):
        if isinstance(v, dict):
            return {k: self.value(x, k) for k, x in v.items() if k not in CODEX_DROP_KEYS}
        if isinstance(v, list):
            if key == "command" and v and all(isinstance(x, str) for x in v):
                return self.argv(v)
            return [self.value(x, key) for x in v]
        if key in CODEX_TIME_KEYS | CODEX_TIME_MS_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
            return CODEX_EPOCH * (1000 if key in CODEX_TIME_MS_KEYS else 1)   # 実の日時は持ち込まない（所要の duration_ms は残す）
        if not isinstance(v, str):
            return v
        if key in CODEX_ID_KEYS:
            return self.dummy(key, v)
        if key in CODEX_KEEP_KEYS:
            return self.dehome(v)[:80]
        if key in CODEX_PATH_KEYS:
            return Path(self.dehome(v)).name
        if key in CODEX_DIR_KEYS:
            return "/Users/test/demo/project"
        if key == "text":
            return self.msg_text(v)
        if key == "encrypted_content":
            return "gAAAA-REDACTED"
        return self.text(v)

    def content(self, c):
        if not isinstance(c, list):
            return self.value(c)
        out = []
        for x in c:
            if isinstance(x, dict):
                y = {k: v for k, v in x.items() if k not in CODEX_DROP_KEYS}
                if isinstance(y.get("text"), str):
                    y["text"] = self.msg_text(y["text"])
                for k in list(y):
                    if k not in ("type", "text"):
                        y[k] = self.value(y[k], k)
                out.append(y)
        return out

    def payload(self, typ, p):
        if not isinstance(p, dict) or typ in CODEX_EMPTY_TYPES:
            return {}
        pt = p.get("type")
        if typ == "event_msg" and pt == "token_count":
            return {"type": "token_count"}
        if typ == "session_meta":
            keep = {k: p[k] for k in ("id", "session_id", "cli_version", "originator", "source",
                                      "model_provider", "history_mode", "cwd", "timestamp") if k in p}
            keep.pop("timestamp", None)
            return self.value(keep)
        if typ == "turn_context":
            return self.value({k: p[k] for k in ("turn_id", "model", "effort", "cwd") if k in p})
        if typ == "compacted":
            return {"message": self.text(p.get("message", ""))}
        out = {}
        for k, v in p.items():
            if k in CODEX_DROP_KEYS:
                continue
            if k == "content":
                out[k] = self.content(v)
            elif k == "arguments" and isinstance(v, str):       # JSON の文字列＝構造を保って値だけ縮める
                try:
                    out[k] = json.dumps(self.value(json.loads(v)), ensure_ascii=False)
                except ValueError:
                    out[k] = self.text(v)
            elif k == "input" and isinstance(v, str):
                out[k] = self.patch(v) if p.get("name") == "apply_patch" else self.text(v)
            elif k == "output":
                if isinstance(v, str) and v.lstrip().startswith("{"):
                    try:
                        out[k] = json.dumps(self.value(json.loads(v)), ensure_ascii=False)
                        continue
                    except ValueError:
                        pass
                out[k] = self.content(v) if isinstance(v, list) else self.value(v, k)
            elif k == "summary":
                out[k] = self.content(v)
            elif k == "item" and isinstance(v, dict):
                out[k] = self.item(v)
            else:
                out[k] = self.value(v, k)
        return out

    def item(self, it):
        ty = it.get("type")
        out = {}
        for k, v in it.items():
            if k in CODEX_DROP_KEYS:
                continue
            if k == "changes" and isinstance(v, dict):         # FileChange: パスは basename・差分は構造だけ
                ch = {}
                for path, c in v.items():
                    c = c if isinstance(c, dict) else {}
                    y = {"type": c.get("type")}
                    if isinstance(c.get("unified_diff"), str):
                        y["unified_diff"] = self.diff(c["unified_diff"])
                    if isinstance(c.get("content"), str):
                        y["content"] = self.lines_of(c["content"])
                    if "move_path" in c:
                        y["move_path"] = Path(self.dehome(c["move_path"])).name if isinstance(c["move_path"], str) else None
                    ch[Path(self.dehome(path)).name] = y
                out[k] = ch
            elif k == "command" and isinstance(v, list):        # CommandExecution: [シェル, -lc, 本文]
                out[k] = self.argv(v)
            elif k in ("content", "summary_text", "raw_content"):
                out[k] = self.content(v)
            elif k == "result" and isinstance(v, dict):
                out[k] = {kk: (self.content(vv) if kk == "content" else self.value(vv, kk))
                          for kk, vv in v.items() if kk not in CODEX_DROP_KEYS}
            elif k == "arguments":
                out[k] = self.value(v, k)
            else:
                out[k] = self.value(v, k)
        out["type"] = ty
        return out

    def line(self, d, i):
        typ = d.get("type")
        slim = {"timestamp": "2026-01-01T00:%02d:%02d.000Z" % (i // 60 % 60, i % 60), "type": typ}
        if "payload" in d:
            slim["payload"] = self.payload(typ, d.get("payload"))
        return slim


def capture_codex_rollout(src, limit, start=None, drop_items=False, home=None):
    """実 rollout の窓（start から limit 行・既定は最初の道具の呼び出しの少し前から）を匿名化して JSONL へ。
    session_meta（先頭）は窓の外でも付ける。同じ種類の雑音（token_count 等）は窓の中で最初の 1 行だけ残す。
    drop_items＝event_msg.item_completed を落とす（item_completed の無い CLI の形を再現）。"""
    raw = []
    for ln in src.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            raw.append(d)
    if start is None:
        first = next((i for i, d in enumerate(raw)
                      if (d.get("payload") or {}).get("type") in ("function_call", "custom_tool_call")), 0)
        start = max(0, first - 4)
    window = raw[start:start + limit]
    if start > 0 and raw and raw[0].get("type") == "session_meta":
        window = [raw[0]] + window
    red = CodexRedactor(home)
    out, seen = [], set()
    for i, d in enumerate(window):
        # 落とす行も先に匿名化する＝ダミーの id と時刻は窓の中の位置で決まる（--drop-items の有無で変わらない）
        slim = red.line(d, i)
        pl = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        key = (d.get("type"), pl.get("type") if d.get("type") == "event_msg" else None)
        if key in CODEX_NOISE:
            if key in seen:
                continue
            seen.add(key)
        if drop_items and d.get("type") == "event_msg" and pl.get("type") == "item_completed":
            continue
        out.append(json.dumps(slim, ensure_ascii=False))
    return "\n".join(out) + ("\n" if out else "")


# ── R144-M3-S0a: 実物の CLI の形（probe_cli.py --capture の生の採取）→ tests/fixtures/live/ ───────────────
# 規則（正本= docs/session-identity.md）: キーと型は実物のまま・値だけ作り直す。cwd は /fixture/<n>・name は s-<n>・
# sid と uuid は n から決定的・ps は claude／tmux とその祖先の鎖だけ（他プロセスの引数は捨て、claude の引数は旗の名前だけ）・
# claude の読み方は expected_rows と同じ source_procs.claude_rest（空白を含む道筋の claude＝デスクトップアプリの中の会話も残し、
# 道筋は空白を含む形のまま LIVE_SPACED_DIR の下へ）・
# lsof は印の名前を作り直す・自己申告は版と effort の列だけ・時刻は全体を同じ差で架空の日付へずらす（間隔と順序と
# procStart＝lstart の一致は保つ）。最後に「元の値が残っていないか」を数えて、1 つでも残れば書かない。
LIVE_FIXTURE_NOW = 978307200                      # 2001-01-01T00:00:00Z（採取の時刻をここへずらす）
LIVE_SPACED_DIR = "/fixture/bin/App Support/"     # 空白を含む道筋の claude の置き場（空白を保つ＝expected_rows の読み方を試せる）
LIVE_FILES = ("agents.json", "ps.txt", "ps_comm.txt", "registry.json", "lsof_marks.json", "self_report.json")
LIVE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "live"
LIVE_ATTEST = "attest.json"                       # probe_cli.py --capture が rc 0 の回に採取先へ書く同じ回の確かめた事実
LIVE_ATTEST_OUT = "cli_attest.json"               # --out を既定から外したときの attest の書き先の名前（<out>/cli_attest.json）
LIVE_SERVER_ATTEST = Path(__file__).resolve().parents[1] / "server" / "cli_attest.json"
# attest の鍵のうち、採取に入らない事実（lsof の版・ロケールで lstart の綴りが変わるか・--permission-mode の選択肢）と、
# 今の表（ui/core/tools.json）に依る数は、採取から数え直せない＝attest の値のまま比べない。ほかの鍵（日付を含む）は全部比べる
# （probe_cli の attest_of が鍵を足したら、比べるか・ここへ足すかを決めるまで断る＝比べ忘れの側に倒れない）
LIVE_ATTEST_NOT_IN_CAPTURE = frozenset(("/claude/help/permission_mode_choices", "/claude/help/permission_mode_lists_default",
                                        "/ps/lstart_localized_without_c_locale", "/lsof/version",
                                        "/codex/tools_json_rows_missing_in_cache", "/codex/tools_json_rows_without_ultra"))
LIVE_SAFE_BASENAMES = frozenset(("claude", "claude.exe", "tmux", "zsh", "-zsh", "bash", "-bash", "sh", "-sh",
                                 "login", "launchd", "zed", "Terminal", "iTerm2", "node"))
LIVE_SAFE_DIRS = ("/bin/", "/usr/bin/", "/sbin/", "/usr/sbin/", "/usr/libexec/", "/opt/homebrew/bin/", "/usr/local/bin/")
LIVE_APP_RE = re.compile(r"\A/(?:System/)?Applications/(?:Utilities/)?[A-Za-z0-9._-]+\.app/Contents/MacOS/[A-Za-z0-9._-]+\Z")
LIVE_ENUM_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9 _.-]{0,39}\Z")
LIVE_FLAG_RE = re.compile(r"\A--?[A-Za-z][A-Za-z0-9-]*\Z")
# --help に載らないが実物の起動に付く内部の旗（部屋の本体と子・Chrome 連携）。これと --help の旗だけを残す
# ＝旗の形をした値の切れ端（引用した文の中の「--何か」）は値として捨てる
LIVE_INTERNAL_FLAGS = frozenset(("--sdk-url", "--spawn", "--no-create-session-in-dir", "--chrome-native-host",
                                 "--append-system-prompt-file"))
# 権限の確認を飛ばす類の旗は --help に載っていても残さない（使い方の癖が公開物に出る）
LIVE_DROP_FLAG_RE = re.compile(r"\A--(?:allow-)?dangerously-")
LIVE_MS_KEYS = frozenset(("startedAt", "statusUpdatedAt", "updatedAt", "nameSince", "until"))
LIVE_ENUM_KEYS = frozenset(("kind", "status", "state", "waitingFor", "entrypoint", "nameSource", "pidDomain"))
LIVE_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LIVE_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_TMUX_FIELD_RE = re.compile(r"\A(.+):@(\d+)\.%(\d+)\Z")
_SOCK_RE = re.compile(r"\A/tmp/cc-socks/\d+\.sock\Z")


def live_uuid(n):
    """n から決定的な uuid（先頭 8 字も n で変える＝裏の行の id〔sid の先頭 8 字〕が重ならない）。"""
    return "%08d-0000-4000-8000-%012d" % (n, n)


def _server_module(name):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    return __import__(name)


def _probe_module():
    """tools/probe_cli.py（attest の数え方と書き方の正本）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    return __import__("probe_cli")


def live_attest_out(out_dir, attest_out=None):
    """attest の書き先: 指定があればそこ・--out が既定（tests/fixtures/live）なら server/cli_attest.json・
    ほかの --out なら <out>/cli_attest.json（試しの回で server を書き換えない）。"""
    if attest_out:
        return Path(attest_out)
    if Path(out_dir).resolve() == LIVE_DIR.resolve():
        return LIVE_SERVER_ATTEST
    return Path(out_dir) / LIVE_ATTEST_OUT


def _live_leaves(doc, path=""):
    """attest の葉 → {"/鍵/鍵": 値}。"""
    if isinstance(doc, dict):
        out = {}
        for key, value in doc.items():
            out.update(_live_leaves(value, path + "/" + str(key)))
        return out
    return {path: doc}


def live_attest_from_capture(src):
    """採取を probe_cli と同じ数え方（summarize → attest_of）に通して attest を作り直す。採取に入らない事実は空のまま
    （attest_of が落とす）・日付は meta.json の capturedAt の日（probe_cli の collect は同じ瞬間に両方を取る）。"""
    pc = _probe_module()
    src = Path(src)
    meta = json.loads((src / "meta.json").read_text(encoding="utf-8"))
    report = json.loads((src / "self.json").read_text(encoding="utf-8"))
    claude, codex = report.get("claude") or {}, report.get("codex") or {}
    registry = {}
    for path in sorted((src / "registry").glob("*.json")) if (src / "registry").is_dir() else []:
        try:
            registry[int(path.stem)] = path.read_bytes()
        except ValueError:
            continue
    raw = lambda name: pc.Res(0, (src / name).read_bytes(), b"", "", 0.0)  # noqa: E731
    models = [{"slug": m.get("slug") if isinstance(m.get("slug"), str) else "",
               "efforts": [e for e in m.get("efforts") or [] if isinstance(e, str)]}
              for m in codex.get("models") or [] if isinstance(m, dict)]
    cap = {"claude_found": True, "claude_version": claude.get("version") or "",
           "help": {"efforts": [e for e in claude.get("efforts") or [] if isinstance(e, str)]},
           "agents": raw("agents.json"), "agents_sec": 0.0, "ps": raw("ps.txt"), "comm": raw("ps_comm.txt"),
           "registry": registry, "consistent": meta.get("consistent", False), "attempts": meta.get("attempts", 0),
           "lstart_localized": None, "u9": json.loads((src / "lsof.json").read_text(encoding="utf-8")), "lsof_version": "",
           "codex": {"found": bool(codex.get("version")), "version": codex.get("version") or "", "models": models},
           "codex_locks": {"locks": 0, "holders": 0}, "config": {}}
    try:
        day = datetime.date.fromtimestamp(float(meta.get("capturedAt"))).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        day = ""
    return pc.attest_of(pc.summarize(cap), day)


def live_attest(src):
    """採取の attest.json（同じ回の確かめた事実）を読み、置ける値だけか（probe_cli.attest_problems）と、採取そのものから
    数え直した値（行数・版・effort の列・登録簿・models_cache の行と ultra の無い行・日付 など）と合うかを確かめる。
    無い・読めない・置けない値がある・合わない、のどれでも止める（何も書かない）。"""
    path = Path(src) / LIVE_ATTEST
    if not path.is_file():
        raise SystemExit("✗ 採取に attest.json が無い＝同じ回の確かめた事実が無い（probe_cli.py --capture で撮り直す）")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit("✗ 採取の attest.json が読めない（probe_cli.py --capture で撮り直す）")
    pc = _probe_module()
    bad = pc.attest_problems(doc)
    if bad:
        raise SystemExit("✗ attest.json に置けない値がある（%d 件: %s）＝書き出さない" % (len(bad), " ".join(bad[:10])))
    try:
        derived = live_attest_from_capture(src)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SystemExit("✗ 採取を数え直せない（%s）＝attest と突き合わせられない" % type(exc).__name__)
    have, want = _live_leaves(doc), _live_leaves(derived)
    keys = sorted((set(have) | set(want)) - LIVE_ATTEST_NOT_IN_CAPTURE)
    wrong = [k for k in keys if k not in have or k not in want or type(have[k]) is not type(want[k]) or have[k] != want[k]]
    if wrong:
        raise SystemExit("✗ attest.json と採取の数が合わない（%d 件: %s）＝同じ回の値でない（probe_cli.py --capture で撮り直す）"
                         % (len(wrong), "・".join("%s（attest %s／採取 %s）" % (k, json.dumps(have.get(k)), json.dumps(want.get(k)))
                                                 for k in wrong[:10])))
    return doc


class LiveRedactor:
    """1 回の採取を通して、同じ元の値には同じダミーを振る（木の親子・pid の結び・sid の一致が切り出し後も成り立つ）。"""

    def __init__(self, meta):
        self.sp = _server_module("source_procs")
        self.home = str(meta.get("home") or "").rstrip("/")
        self.user = str(meta.get("user") or "")
        self.host = str(meta.get("host") or "")
        self.delta = LIVE_FIXTURE_NOW - int(float(meta.get("capturedAt") or LIVE_FIXTURE_NOW))
        self.maps = {"sid": {}, "cwd": {}, "name": {}, "tty": {}, "alias": {}, "app": {}, "tmux": {}, "bridge": {}}
        self.pids = {0: 0, 1: 1}
        self.secrets = set()       # 置き換えた元の値（書き出す前の漏れ検査に使う）
        self.kept = set()          # そのまま残した公開の語（列挙の値・系の道筋・旗・版）＝漏れ検査の対象外
        self.flags = frozenset(LIVE_INTERNAL_FLAGS)   # 残してよい旗の名前（capture_live が --help の旗を足す）

    def _n(self, kind, value):
        table = self.maps[kind]
        if value not in table:
            table[value] = len(table) + 1
            if isinstance(value, str) and kind != "tty":      # 端末の名前（ttysNNN）は私的でない＝漏れ検査に入れない
                self.secrets.add(value)
        return table[value]

    def alloc_pids(self, pids):
        """元の pid を小さい順に 100 から振り直す（相対の順は保つ）。"""
        for pid in sorted(p for p in set(pids) if p not in self.pids):
            self.pids[pid] = 100 + len(self.pids) - 2

    def pid(self, value):
        if type(value) is not int:
            return value
        if value not in self.pids:
            self.alloc_pids([value])
        return self.pids[value]

    def sid(self, value):
        return live_uuid(self._n("sid", value)) if isinstance(value, str) and value else value

    def cwd(self, value):
        return "/fixture/%d" % self._n("cwd", value) if isinstance(value, str) else value

    def name(self, value):
        return "s-%d" % self._n("name", value) if isinstance(value, str) else value

    def ms(self, value):
        return value + self.delta * 1000 if type(value) is int and value > 0 else value

    def lstart(self, text):
        """「曜 月 日 時:分:秒 年」（UTC）を同じ差でずらす。読めなければ固定のダミー。"""
        parts = str(text).split()
        try:
            hms = [int(x) for x in parts[3].split(":")]
            epoch = calendar.timegm((int(parts[4]), LIVE_MONTHS.index(parts[1]) + 1, int(parts[2]),
                                     hms[0], hms[1], hms[2], 0, 0, 0)) + self.delta
        except (IndexError, ValueError):
            epoch = LIVE_FIXTURE_NOW
        t = time.gmtime(epoch)
        return "%s %s %2d %02d:%02d:%02d %d" % (LIVE_DAYS[t.tm_wday], LIVE_MONTHS[t.tm_mon - 1], t.tm_mday,
                                                 t.tm_hour, t.tm_min, t.tm_sec, t.tm_year)

    def tty(self, value):
        return value if value in self.sp.NO_TTY else "ttys%03d" % self._n("tty", value)

    def exe(self, word):
        """実行ファイルの道筋: 知っている名前で系の置き場なら残す・ホームの下は /fixture/bin・知らない名前は別名。"""
        base = os.path.basename(word)
        if base in LIVE_SAFE_BASENAMES:
            if "/" not in word or word.startswith(LIVE_SAFE_DIRS) or LIVE_APP_RE.match(word):
                self.kept.add(word)
                return word
            self.secrets.add(word)
            return "/fixture/bin/" + base
        self.secrets.add(word)
        if LIVE_APP_RE.match(word):
            n = self._n("app", word)
            return "/Applications/App%d.app/Contents/MacOS/app%d" % (n, n)
        return "/fixture/bin/proc%d" % self._n("alias", word)

    def spaced_exe(self, args):
        """空白を含む道筋の claude（デスクトップアプリの中の会話）の実行ファイル → 空白を含む形のまま
        LIVE_SPACED_DIR の下の同じ名前（claude／claude.exe）。元の道筋は漏れ検査へ。"""
        head = str(args).split(" -", 1)[0].strip()
        self.secrets.add(head)
        return LIVE_SPACED_DIR + os.path.basename(head)

    def args(self, args):
        """claude の引数は旗の名前（--help に載る物と内部の旗だけ・値は捨てる）と会話でないサブコマンドと裏の会話のプロセスの
        サブコマンド（bg-spare・bg-pty-host＝U15・expected_rows が外す印）だけ。権限の確認を飛ばす類の旗は載っていても落とす。
        他のプロセスは実行ファイルだけ。claude かどうかと実行ファイルの後ろの語は expected_rows と同じ読み方（source_procs.claude_rest）。"""
        words = str(args).split()
        if not words:
            return ""
        rest = self.sp.claude_rest(args)
        if rest is None:
            head = self.exe(words[0])
            for w in words[1:]:
                self.secrets.add(w)
            return head
        head = self.exe(words[0]) if self.sp.proc_name(args) in self.sp.CLAUDE_NAMES else self.spaced_exe(args)
        out = [head]
        for i, w in enumerate(rest, 1):
            flag = w.split("=", 1)[0]
            if LIVE_FLAG_RE.match(flag) and flag in self.flags and not LIVE_DROP_FLAG_RE.match(flag):
                out.append(flag)
                self.kept.add(flag)
                if "=" in w:
                    self.secrets.add(w.split("=", 1)[1])
            elif i == 1 and (w in self.sp.NOT_SESSION_SUBCOMMANDS or w in self.sp.BG_SESSION_SUBCOMMANDS):
                out.append(w)
                self.kept.add(w)
            else:
                self.secrets.add(w)
        return " ".join(out)

    def enum(self, value):
        if isinstance(value, str) and LIVE_ENUM_RE.match(value):
            self.kept.add(value)
            return value
        if isinstance(value, str):
            self.secrets.add(value)
            return "x"
        return value

    def keep(self, value):
        """公開の語（版・effort の名前）をそのまま残す印。"""
        self.kept.add(value)
        return value

    def dummy(self, value):
        """知らない鍵の値は型だけ残す。"""
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, str):
            self.secrets.add(value)
            return "x"
        if isinstance(value, (int, float)):
            return type(value)(0)
        return [] if isinstance(value, list) else {}

    def agent_row(self, row):
        if not isinstance(row, dict):
            return row
        out = {}
        for key, value in row.items():
            if key == "pid":
                out[key] = self.pid(value)
            elif key == "sessionId":
                out[key] = self.sid(value)
            elif key == "cwd":
                out[key] = self.cwd(value)
            elif key == "name":
                out[key] = self.name(value)
            elif key in LIVE_MS_KEYS:
                out[key] = self.ms(value)
            elif key in LIVE_ENUM_KEYS:
                out[key] = self.enum(value)
            elif key == "id" and isinstance(value, str):
                sid = row.get("sessionId")
                self.secrets.add(value)
                out[key] = (self.sid(sid)[:8] if isinstance(sid, str) and sid[:8] == value
                            else "b%07d" % self._n("alias", "id:" + value))
            else:
                out[key] = self.dummy(value)
        return out

    def registry_entry(self, entry):
        if not isinstance(entry, dict):
            return entry
        out = {}
        for key, value in entry.items():
            if key in ("pid", "sessionId", "cwd", "name") or key in LIVE_MS_KEYS or key in LIVE_ENUM_KEYS:
                out[key] = self.agent_row({key: value})[key]
            elif key == "procStart":
                out[key] = self.lstart(value)
            elif key == "formerNames" and isinstance(value, list):
                # 実物は {name, sessionId, until} の並び（文字列の並びの版にも備える）
                out[key] = [self.registry_entry(x) if isinstance(x, dict) else self.name(x) if isinstance(x, str)
                            else self.dummy(x) for x in value]
            elif key == "messagingSocketPath" and isinstance(value, str):
                self.secrets.add(value)
                out[key] = ("/tmp/cc-socks/%d.sock" % self.pid(entry.get("pid")) if _SOCK_RE.match(value)
                            else "/fixture/sock/%d.sock" % self.pid(entry.get("pid")))
            elif key == "bridgeSessionId" and isinstance(value, str):
                out[key] = "bridge-%d" % self._n("bridge", value) if value else value
            elif key == "tmux" and isinstance(value, str):
                m = _TMUX_FIELD_RE.match(value)
                self.secrets.add(value)
                out[key] = ("t-%d:@%s.%%%s" % (self._n("tmux", m.group(1)), m.group(2), m.group(3)) if m
                            else "t-0:@0.%0")
            elif key == "version" and isinstance(value, str):
                out[key] = self.keep(value) if re.fullmatch(r"\d+(\.\d+)+", value) else "0.0.0"
            elif key == "peerProtocol" and type(value) is int:
                out[key] = value
            elif key == "peerFeatures" and isinstance(value, list):
                out[key] = ["feature-%d" % (i + 1) for i in range(len(value))]
                self.secrets.update(x for x in value if isinstance(x, str))
            else:
                out[key] = self.dummy(value)
        return out


def _live_ps_lines(text):
    """生の ps の出力 → [(pid, ppid, tty, lstart, args の全文)]（匿名化は全文の旗から作る＝400 字で切らない）。"""
    out = []
    for line in text.splitlines():
        parts = line.split(None, 8)
        if len(parts) < 8:
            continue
        try:
            out.append((int(parts[0]), int(parts[1]), parts[2], " ".join(parts[3:8]), parts[8] if len(parts) > 8 else ""))
        except ValueError:
            continue
    return out


def _live_comm(text):
    """生の `ps -o pid=,comm=,args=` → {pid: comm（16 字の固定幅の列）}。"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+) ", line)
        if m:
            out[int(m.group(1))] = line[m.end():][:16].rstrip()
    return out


def _lsof_rewrite(text, red, paths):
    """`lsof -F pcn0` の出力の p（pid）と n（印の道筋）を作り直す（区切りの NUL と改行は保つ）。"""
    sets = []
    for line in str(text).split("\n"):
        fields = []
        for field in line.split("\0"):
            if field.startswith("p") and field[1:].isdigit():
                field = "p%d" % red.pid(int(field[1:]))
            elif field.startswith("n"):
                field = "n" + paths.get(field[1:], "/fixture/unknown")
            fields.append(field)
        sets.append("\0".join(fields))
    return "\n".join(sets)


_LEAK_TOKEN_RE = re.compile(r"[^\s\"',:/\\\x00\[\]{}()=]+")


def _leaks(texts, red, public=()):
    """書き出す物に元の値（ホーム・ユーザー名・ホスト名・置き換えた値）が残っている数（値は出さない）。

    8 字以上の元の値は部分一致で、4〜7 字の値は語の一致で数える（短い値が鍵の名前の一部に当たる誤検知を避ける）。
    そのまま残した公開の語（列挙の値・系の道筋・旗・版・effort の名前）と、public（この texts が載せてよい公開の語）と
    同じ値は数えない。
    ホーム・ユーザー名・ホスト名は大小を無視して、4 字以上は部分一致・3 字以下は語の一致で数える
    （短いホスト名は「MacOS」のような一般の語の中に当たる＝部分一致では誤検知・飛ばすと語として出た漏れを見逃す）。"""
    safe = set(LIVE_SAFE_BASENAMES) | red.kept | {v for v in public if isinstance(v, str)}
    long_values, short_values = [], set()
    for value in map(str, red.secrets):
        if len(value) < 4 or value in safe or LIVE_FLAG_RE.match(value):
            continue
        if len(value) >= 8:
            long_values.append(value)
        else:
            short_values.add(value)
    idents = {v.lower() for v in (red.home, red.user, red.host, red.host.split(".")[0]) if v}
    long_idents = [v for v in idents if len(v) >= 4]
    short_idents = {v for v in idents if len(v) < 4}
    count = 0
    for text in texts:
        low = text.lower()
        count += sum(text.count(v) for v in long_values)
        count += sum(1 for token in _LEAK_TOKEN_RE.findall(text) if token in short_values)
        count += sum(low.count(v) for v in long_idents)
        count += sum(1 for token in re.findall(r"[a-z0-9]+", low) if token in short_idents)
        count += text.count("/Users/") + text.count("~/")
    return count


def capture_live(src, out_dir, attest_out=None):
    """probe_cli.py --capture の採取 → 匿名化した fixtures/live/ の 6 ファイルと、同じ回の確かめた事実（attest・書き先は
    live_attest_out）。attest が無い・置けない値・採取と数が合わない・漏れが 1 つでもある（attest も数える）なら、どれも書かない。"""
    src = Path(src)
    attest = live_attest(src)
    meta = json.loads((src / "meta.json").read_text(encoding="utf-8"))
    red = LiveRedactor(meta)
    sp = red.sp
    agents = json.loads((src / "agents.json").read_text(encoding="utf-8"))
    lines = _live_ps_lines((src / "ps.txt").read_text(encoding="utf-8", errors="replace"))
    comm = _live_comm((src / "ps_comm.txt").read_text(encoding="utf-8", errors="replace"))
    lsof = json.loads((src / "lsof.json").read_text(encoding="utf-8"))
    report = json.loads((src / "self.json").read_text(encoding="utf-8"))
    help_flags = (report.get("claude") or {}).get("flags")
    if not isinstance(help_flags, list) or not help_flags:
        raise SystemExit("✗ 採取に --help の旗の一覧が無い＝旗を検められない（probe_cli.py --capture で撮り直す）")
    red.flags = frozenset(f for f in help_flags if isinstance(f, str) and LIVE_FLAG_RE.match(f)) | LIVE_INTERNAL_FLAGS
    registry = {}
    for path in sorted((src / "registry").glob("*.json")) if (src / "registry").is_dir() else []:
        try:
            registry[int(path.stem)] = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
    # ps は claude／tmux とその祖先の鎖だけ（claude は expected_rows と同じ読み方＝空白を含む道筋の claude も）
    by_pid = {pid: (ppid, tty, lstart, args) for pid, ppid, tty, lstart, args in lines}
    keep = set()
    for pid, (_, _, _, args) in by_pid.items():
        if sp.claude_rest(args) is not None or sp.proc_name(args) == "tmux":
            cur = pid
            while cur in by_pid and cur not in keep:
                keep.add(cur)
                cur = by_pid[cur][0]
    agent_pids = [row.get("pid") for row in agents if isinstance(row, dict) and type(row.get("pid")) is int]
    red.alloc_pids(list(keep) + agent_pids + list(registry) + [lsof.get("holder") or 0])
    # 一覧は元の順・元のキーのまま
    agents_out = [red.agent_row(row) for row in agents]
    ps_out, comm_out = [], []
    for pid in sorted(keep, key=red.pid):
        ppid, tty, lstart, args = by_pid[pid]
        new_args = red.args(args)
        new_tty = red.tty(tty)
        ps_out.append("%5d %5d %-8s %s     %s" % (red.pid(pid), red.pid(ppid), new_tty, red.lstart(lstart), new_args))
        real_exe = str(args).split()[0] if str(args).split() else ""
        real_comm = comm.get(pid, "")
        new_exe = new_args.split()[0] if new_args else ""
        kept = new_exe == real_exe and real_comm and real_exe.startswith(real_comm)
        comm_out.append("%5d %-16s %s" % (red.pid(pid), real_comm if kept else new_exe[:16], new_args))
    registry_out = [red.registry_entry(registry[pid]) for pid in sorted(registry, key=red.pid)]
    # 印の lsof: 使い捨ての印の道筋を /fixture/codex/thread-writer-locks/<uuid>.lock へ
    paths, fixture_marks = {}, {}
    for i, role in enumerate(("held", "held2", "idle", "missing"), 1):
        real = lsof.get("marks", {}).get(role, "")
        fixture = "/fixture/codex/thread-writer-locks/%s.lock" % live_uuid(900 + i)
        fixture_marks[role] = fixture
        for p in (real, os.path.join(lsof.get("real", ""), os.path.basename(real))):
            if p:
                paths[p] = fixture
                red.secrets.add(p)
    for d in (lsof.get("dir"), lsof.get("real")):
        if d:
            red.secrets.add(d)
    cases = []
    for case in lsof.get("cases", []):
        err = str(case.get("stderr") or "")
        first = err.split("\n", 1)[0]
        for real, fixture in sorted(paths.items(), key=lambda kv: -len(kv[0])):
            first = first.replace(real, fixture)
        cases.append({"case": case.get("case"), "roles": case.get("roles"),
                      "marks": [fixture_marks.get(r, "") for r in case.get("roles") or []],
                      "rc": case.get("rc"), "stdout": _lsof_rewrite(case.get("stdout") or "", red, paths),
                      "stderr_lines": len([x for x in err.split("\n") if x.strip()]), "stderr_first": first})
    lsof_out = {"argv": ["/usr/sbin/lsof", "-nP", "-w", "-F", "pcn0", "--", "<印>"], "marks": fixture_marks,
                "holder": red.pid(lsof.get("holder") or 0), "cases": cases}
    models = []
    for i, model in enumerate((report.get("codex") or {}).get("models") or [], 1):
        if isinstance(model, dict):
            if isinstance(model.get("slug"), str):
                red.secrets.add(model["slug"])
            models.append({"id": "m-%d" % i, "efforts": [red.keep(e) for e in model.get("efforts") or []
                                                        if isinstance(e, str) and LIVE_ENUM_RE.match(e)]})
    version = lambda v: red.keep(v) if isinstance(v, str) and re.fullmatch(r"\d+(\.\d+)+", v) else ""  # noqa: E731
    report_out = {"claude": {"version": version((report.get("claude") or {}).get("version")),
                             "efforts": [red.keep(e) for e in (report.get("claude") or {}).get("efforts") or []
                                         if isinstance(e, str) and LIVE_ENUM_RE.match(e)]},
                  "codex": {"version": version((report.get("codex") or {}).get("version")), "models": models}}
    texts = {
        "agents.json": json.dumps(agents_out, ensure_ascii=False, indent=1) + "\n",
        "ps.txt": "\n".join(ps_out) + "\n",
        "ps_comm.txt": "\n".join(comm_out) + "\n",
        "registry.json": json.dumps(registry_out, ensure_ascii=False, indent=1) + "\n",
        "lsof_marks.json": json.dumps(lsof_out, ensure_ascii=False, indent=1) + "\n",
        "self_report.json": json.dumps(report_out, ensure_ascii=False, indent=1) + "\n",
    }
    # attest も同じ門で数える。attest の日付は採取の日と一致を確かめた公開の事実（attest が載せる物）＝attest の中でだけ数えない
    # （2026-11-24 の実物の採取で、捨てた引数の 1 つが採取の日と同じ字だった）
    attest_body = _probe_module().attest_text(attest)
    leaks = _leaks(texts.values(), red) + _leaks([attest_body], red, public=(attest.get("attested"),))
    if leaks:
        raise SystemExit("✗ 匿名化の後に元の値が %d 件残った＝書き出さない（規則を直してから撮り直す）" % leaks)
    out_dir = Path(out_dir)
    attest_path = live_attest_out(out_dir, attest_out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (out_dir / name).write_text(text, encoding="utf-8")
    attest_path.parent.mkdir(parents=True, exist_ok=True)
    attest_path.write_text(attest_body, encoding="utf-8")
    return {"files": len(texts), "procs": len(ps_out), "rows": len(agents_out), "registry": len(registry_out),
            "attest": str(attest_path)}


# ── 生の採取の後始末（2026-11-24・正本= docs/session-identity.md の 6 節）────────────────────────────────────────
# 匿名化が通って書き出しが全部済んだら、生の採取（実物の値が入ったフォルダ）をその場で消す＝人に「消してください」と頼む
# 手間をなくし、実物の値が残る時間を短くする。消すのは「生の採取だと分かる」ときだけ（raw_capture_files が断らない）:
# 採取先そのものがシンボリックリンクでない・解決した先がリポジトリ（作業ツリーと元のリポジトリ＝probe_cli.inside_repo）の外・
# 名前が probe_cli の採取先の頭（CAPTURE_PREFIX）で始まる・書き出し先（--out・attest）が採取の中にない・中が probe_cli の書く物
# だけ（CAPTURE_FILES と registry/ の下の <数>.json・シンボリックリンクなし）。どれかが外れたら消さずに理由を 1 行出す
# （書き出しは済んでいる＝終了コードは 0 のまま）。断った回（capture_live の SystemExit）は消さない。
_RAW_REGISTRY_RE = re.compile(r"\A\d+\.json\Z")


def _inside(path, folder):
    try:
        Path(path).resolve().relative_to(folder)
        return True
    except ValueError:
        return False


def raw_capture_files(src, written=()):
    """生の採取 src → (消すファイル, 消すフォルダ〔深い順〕, 断る理由)。断る理由が空でなければ消さない（並びは空）。"""
    pc = _probe_module()
    src = Path(src)
    if src.is_symlink():
        return [], [], "採取先がシンボリックリンク"
    real = src.resolve()
    if pc.inside_repo(real):
        return [], [], "採取先がリポジトリの中"
    if not real.name.startswith(pc.CAPTURE_PREFIX):
        return [], [], "採取先の名前が %s で始まらない" % pc.CAPTURE_PREFIX
    if any(_inside(path, real) for path in written):
        return [], [], "書き出し先が採取の中"
    files, folders, links, unknown = [], [], 0, 0
    try:
        with os.scandir(real) as entries:
            for entry in entries:
                if entry.is_symlink():
                    links += 1
                elif entry.name in pc.CAPTURE_FILES and entry.is_file(follow_symlinks=False):
                    files.append(Path(entry.path))
                elif entry.name == pc.CAPTURE_REGISTRY and entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
                    with os.scandir(entry.path) as subs:
                        for sub in subs:
                            if sub.is_symlink():
                                links += 1
                            elif _RAW_REGISTRY_RE.match(sub.name) and sub.is_file(follow_symlinks=False):
                                files.append(Path(sub.path))
                            else:
                                unknown += 1
                else:
                    unknown += 1
    except OSError as exc:
        return [], [], "採取先の中を読めない（%s）" % type(exc).__name__
    if links:
        return [], [], "採取先にシンボリックリンクがある（%d 件）" % links
    if unknown:
        return [], [], "採取先に probe_cli の書かない物がある（%d 件）" % unknown
    return files, folders + [real], ""


def discard_raw(src, written=()):
    """生の採取を消す → (消した, 1 行の説明)。消すのは raw_capture_files が断らないときだけ。消し方は調べた名前で 1 つずつ
    （ファイルは unlink・フォルダは空のときだけ rmdir）＝調べた後に何かが増えても巻き込まない（そのときはフォルダが残る）。"""
    files, folders, why = raw_capture_files(src, written)
    if why:
        return False, why
    try:
        for path in files:
            os.unlink(path)
        for path in folders:
            os.rmdir(path)
    except OSError as exc:
        return False, "消す途中で止めた（%s・残りは手で消す）" % type(exc).__name__
    return True, "%d ファイル" % len(files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("transcript", "jobs", "codex", "events", "codex_rollout", "live"),
                        default="transcript", help="入力形式（既定: transcript）")
    parser.add_argument("--out", help="live: 書き出す先（既定: tests/fixtures/live）")
    parser.add_argument("--attest-out", help="live: 同じ回の確かめた事実（attest）の書き先（既定: --out が既定なら "
                                             "server/cli_attest.json・--out を別に指したら <out>/cli_attest.json）")
    parser.add_argument("--keep-raw", action="store_true",
                        help="live: 書き出しが済んでも生の採取（採取先）を消さない（既定は消す＝生の採取だと分かるときだけ）")
    parser.add_argument("--limit", type=int, help="末尾行数 / 直近スレッド数（codex: 5、codex_rollout: 60、他: 12）")
    parser.add_argument("--start", type=int, help="codex_rollout: 窓の先頭の行（既定: 最初の道具の呼び出しの 4 行前）")
    parser.add_argument("--drop-items", action="store_true",
                        help="codex_rollout: event_msg.item_completed を落とす（item_completed の無い CLI の形）")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="transcript/events: 入力 出力名 [行数]、jobs/codex_rollout: 入力 出力名、codex: [出力名=recent]")
    args = parser.parse_args(argv)
    if args.kind == "live":
        if len(args.paths) != 1:
            parser.error("live は tools/probe_cli.py --capture の採取先を 1 つ指定してください")
        out = Path(args.out) if args.out else LIVE_DIR
        done = capture_live(Path(args.paths[0]), out, args.attest_out)
        print(f"✓ {out}（{done['files']} ファイル・一覧 {done['rows']} 行・木 {done['procs']} 本・登録簿 {done['registry']}"
              f"・匿名化済み＝元の値の残り 0 件）・attest {done['attest']}（同じ回の確かめた事実・採取と数が一致）。"
              "次は grep と目視・禁止語の検査・tests/test_fixture_anonymity.py・tests/test_live_contract.py")
        # 書き出しが全部済んだ後だけ（断った回は capture_live の SystemExit で ここへ来ない＝生の採取は残る）
        if args.keep_raw:
            print("▶ 生の採取は残した（--keep-raw）: %s（済んだら消す）" % args.paths[0])
        else:
            removed, why = discard_raw(args.paths[0], written=(out, done["attest"]))
            print("▶ 生の採取を消した（%s）: %s" % (why, args.paths[0]) if removed
                  else "⚠ 生の採取は消さない（%s）: %s（済んだら手で消す）" % (why, args.paths[0]))
        return
    if args.kind == "codex_rollout":
        if len(args.paths) != 2:
            parser.error("codex_rollout は入力（rollout-*.jsonl）と出力名を指定してください")
        name = args.paths[1]
        if Path(name).name != name or name in (".", ".."):
            parser.error("出力名にディレクトリは指定できません")
        name += "" if name.endswith(".jsonl") else ".jsonl"
        limit = args.limit if args.limit is not None else 60
        if limit < 1 or (args.start is not None and args.start < 0):
            parser.error("--limit は1以上・--start は0以上で指定してください")
        content = capture_codex_rollout(Path(args.paths[0]), limit, args.start, args.drop_items)
        out = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "codex_rollout" / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8")
        print(f"✓ {out} ({content.count(chr(10))}行・匿名化済み＝本文は先頭十数字＋長さ・id はダミー・パスは basename)")
        return
    if args.kind == "codex":
        if len(args.paths) > 1:
            parser.error("codex は出力名だけを指定してください")
        name = args.paths[0] if args.paths else "recent"
    else:
        counts = (2, 3) if args.kind in ("transcript", "events") else (2,)
        if len(args.paths) not in counts:
            parser.error(f"{args.kind} は入力パスと出力名を指定してください")
        src, name = Path(args.paths[0]), args.paths[1]
    limit = args.limit if args.limit is not None else (5 if args.kind == "codex" else 12)
    if len(args.paths) == 3:
        if args.limit is not None:
            parser.error("位置引数の行数と --limit は同時に指定できません")
        try:
            limit = int(args.paths[2])
        except ValueError:
            parser.error("行数は整数で指定してください")
    # transcript の従来のスライス挙動（0・負数も含む）は維持する。
    if args.kind != "transcript" and limit < 1:
        parser.error("--limit は1以上で指定してください")
    if args.kind == "transcript":
        capture_transcript(src, name, limit)
        return
    if Path(name).name != name or name in (".", ".."):
        parser.error("出力名にディレクトリは指定できません")
    suffix = ".jsonl" if args.kind == "events" else ".json"
    if not name.endswith(suffix):
        name += suffix
    if args.kind == "jobs":
        data = capture_jobs(src)
    elif args.kind == "codex":
        data = capture_codex(Path(os.environ.get("OFFICE_HOME") or Path.home()), limit)
    else:
        data = capture_events(src, limit)
    content = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    directory = "claude_bg" if args.kind == "jobs" else args.kind
    out = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / directory / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    print(f"✓ {out} (匿名化済み)")


if __name__ == "__main__":
    main()
