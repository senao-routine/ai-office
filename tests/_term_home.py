# -*- coding: utf-8 -*-
"""R144-M3-S2a（新しく始める）の試験の土台: 一時の HOME・DATA・設定と、偽の claude／codex（--version に版を答えるだけ）で
office_server を新しく読む。本物の ~/.claude・~/.codex・本番 4780 には触らない。モデルは呼ばない（偽の CLI は何もしない）。

  home = TermHome()          # 環境を差し替えて office_server を読む（home.office）
  home.stay("claude")        # 偽の CLI を端末の中で起き続けさせる（既定はすぐ終わる）
  home.set_term_version("claude", "3.0.0")   # 端末の環境でだけ別の版を答える（cwd の .fake-version はプロジェクトの中だけの版）
  home.close()               # 端末を閉じ、環境を戻し、一時フォルダを消す

HOME と OFFICE_HOME は同じ一時のフォルダ（子に渡す HOME と旗の門が読む設定の道筋がそろう形）。「一時の置き場」の判定の対象は
OFFICE_SCRATCH_ROOTS で root/scratch だけに差し替える＝チェックアウトが /tmp や /private/var/folders の下にあっても、正常系の
フォルダ（root/work）が候補から外れない（本番の除外の条件は緩めない・除外の試験は root/scratch の下に置く）。
"""
import importlib.util
import json
import os
import pathlib
import sqlite3
import tempfile
import uuid
from contextlib import closing

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / "artifacts" / ".tmp"
ENV_KEYS = ("HOME", "OFFICE_HOME", "OFFICE_DATA", "OFFICE_CONFIG", "OFFICE_CLAUDE_BIN", "OFFICE_CODEX_BIN", "OFFICE_PTY_SHELL",
            "OFFICE_AGENTS_CLI", "OFFICE_FAKE_NOTIFY", "OFFICE_IDENTITY", "OFFICE_SCRATCH_ROOTS")
# 偽の CLI: --version には、起動の場の cwd に .fake-version があればそれ（版を切り替える shim の形）、端末の環境（TERM が dumb でない）で
# <道具>.version_term があればそれ、ほかは隣の版のファイルを答える・印のファイル（<道具>.stay）があれば起き続ける・ほかは何もせず終わる
FAKE_CLI = ('#!/bin/sh\nif [ "$1" = "--version" ]; then\n'
            '  if [ -f "$PWD/.fake-version" ]; then cat "$PWD/.fake-version"; exit 0; fi\n'
            '  if [ "$TERM" != "dumb" ] && [ -f "{version_term}" ]; then cat "{version_term}"; exit 0; fi\n'
            '  cat "{version}"; exit 0\nfi\n'
            'if [ -f "{stay}" ]; then exec sleep 30; fi\nexit 0\n')
CODEX_COLUMNS = ("id TEXT PRIMARY KEY", "rollout_path TEXT NOT NULL DEFAULT ''", "created_at INTEGER NOT NULL DEFAULT 0",
                 "updated_at INTEGER NOT NULL", "source TEXT NOT NULL DEFAULT 'vscode'", "cwd TEXT NOT NULL",
                 "archived INTEGER NOT NULL DEFAULT 0", "thread_source TEXT", "originator TEXT")


class TermHome:
    def __init__(self):
        TMP.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="term-s2a-", dir=TMP)
        self.root = pathlib.Path(self._tmp.name)
        self.home, self.data, self.bin = self.root / "home", self.root / "data", self.root / "bin"
        self.scratch = self.root / "scratch"         # 試験の「一時の置き場」（OFFICE_SCRATCH_ROOTS）
        for d in (self.home / ".claude", self.home / ".codex", self.data, self.bin, self.scratch):
            d.mkdir(parents=True)
        self.notify = self.root / "notify.log"
        self.config = self.data / "office_config.json"
        self.cli = {}
        for kind in ("claude", "codex"):
            self.set_version(kind, "1.2.3")
            exe = self.bin / kind
            exe.write_text(FAKE_CLI.format(version=self.bin / f"{kind}.version", stay=self.bin / f"{kind}.stay",
                                           version_term=self.bin / f"{kind}.version_term"), encoding="utf-8")
            exe.chmod(0o755)
            self.cli[kind] = str(exe)
        self._saved = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ.update({"HOME": str(self.home), "OFFICE_HOME": str(self.home), "OFFICE_DATA": str(self.data),
                           "OFFICE_CONFIG": str(self.config),
                           "OFFICE_CLAUDE_BIN": self.cli["claude"], "OFFICE_CODEX_BIN": self.cli["codex"],
                           "OFFICE_PTY_SHELL": "/bin/sh", "OFFICE_AGENTS_CLI": "0", "OFFICE_FAKE_NOTIFY": str(self.notify),
                           "OFFICE_IDENTITY": "0", "OFFICE_SCRATCH_ROOTS": str(self.scratch)})
        spec = importlib.util.spec_from_file_location("office_server_s2a_" + uuid.uuid4().hex[:8], ROOT / "server" / "office_server.py")
        self.office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.office)

    def set_version(self, kind, text, clear=True):
        """偽の CLI が --version に答える文。clear=False は控え（10 分）を消さない＝CLI が裏で更新された形。"""
        (self.bin / f"{kind}.version").write_text(text + "\n", encoding="utf-8")
        cache = getattr(getattr(self, "office", None), "_CLI_VERSION", None)
        if cache is not None and clear:
            cache.clear()

    def set_term_version(self, kind, text):
        """端末の環境（TERM が dumb でない）でだけ答える版（None で消す）。"""
        path = self.bin / f"{kind}.version_term"
        if text is None:
            if path.exists():
                path.unlink()
        else:
            path.write_text(text + "\n", encoding="utf-8")

    def stay(self, kind, on=True):
        mark = self.bin / f"{kind}.stay"
        if on:
            mark.write_text("1", encoding="utf-8")
        elif mark.exists():
            mark.unlink()

    def write_config(self, data):
        self.config.write_text(json.dumps(data), encoding="utf-8")

    def folder(self, name):
        path = self.root / "work" / name
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def codex_threads(self, rows, columns=CODEX_COLUMNS):
        """~/.codex/state_5.sqlite の threads（本物の列のうち候補が読む物だけ）。rows は列の名前→値の dict の並び。"""
        path = self.home / ".codex" / "state_5.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("DROP TABLE IF EXISTS threads")
            db.execute(f"CREATE TABLE threads ({', '.join(columns)})")
            for i, row in enumerate(rows):
                row = {"id": f"thread-{i:04d}", **row}
                names = list(row)
                db.execute(f"INSERT INTO threads ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                           [row[n] for n in names])
            db.commit()

    def audit(self, kind=None):
        path = self.home / ".claude" / "office_actions_audit.jsonl"
        try:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except FileNotFoundError:
            return []
        return [r for r in rows if kind is None or r.get("kind") == kind]

    def ledger(self):
        path = self.data / "cli_attest_local.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def close(self):
        try:
            self.office.office_pty.close_all()
        finally:
            for k, v in self._saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self._tmp.cleanup()


def handler_call(office, method, path, data=None, headers=None, client="127.0.0.1"):
    """本物の Handler を、ソケットなしで 1 回呼ぶ（tests/test_office_pty.py の TermApiTest と同じ作り）→ (番号, 本文の bytes)。
    POST にはブラウザの画面と同じく Origin を付ける（_STRICT_POST）。headers の値 None はその鍵を外す。"""
    import io
    body = b"" if data is None else json.dumps(data).encode("utf-8")
    h = office.Handler.__new__(office.Handler)
    h.path, h.command = path, method
    h.request_version = "HTTP/1.1"
    h.requestline = f"{method} {path} HTTP/1.1"
    h.client_address = (client, 50000)
    base = {"Host": "127.0.0.1:4780", "X-Office-Local": "1", "Content-Type": "application/json",
            "Content-Length": str(len(body))}
    if method == "POST":
        base["Origin"] = "http://127.0.0.1:4780"
    for k, v in (headers or {}).items():
        if v is None:
            base.pop(k, None)
        else:
            base[k] = v
    h.headers = base
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    getattr(h, f"do_{method}")()
    raw = h.wfile.getvalue()
    head, _, rest = raw.partition(b"\r\n\r\n")
    return int(head.split(b"\r\n", 1)[0].split()[1]), rest
