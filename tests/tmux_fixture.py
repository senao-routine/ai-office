# -*- coding: utf-8 -*-
"""R142-S3a: 置き場の地図（server/office_hosts.py）の試験の道具。本人の tmux には読むのも書くのも触れない:

  FakeTmuxWorld  一時フォルダに「偽の tmux」（受けた命令を log.jsonl へ 1 行ずつ書き、world.json の出力を返すだけ）と、
                 生きたソケット（accept して閉じるだけ・tmux ではない）を置き、OFFICE_TMUX_DIR・OFFICE_HOME をそこへ向ける。
  Disposable     本物の tmux を使う試験の使い捨てのサーバー（一時フォルダの -S だけ・-L は使わない・終わったら
                 kill-server してフォルダごと消す）。
  ps_line・live_of・pane・client・sid  合成の ps の行・一覧（parse_live）・list-panes／list-clients の行・会話の id。
"""
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
import office_hosts  # noqa: E402
import source_claude_bg  # noqa: E402

LSTART = "Fri Dec 29 22:31:58 2000"
MIN_ENV_KEYS = ("PATH", "HOME", "LANG", "TERM")

# 偽の tmux の本体（python・-I で起こす）。引数は「-S <ソケット> <命令> …」の形だけを受ける
FAKE_TMUX_PY = r'''
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
with open(os.path.join(here, "log.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": args, "env": sorted(os.environ)}) + "\n")
with open(os.path.join(here, "world.json"), encoding="utf-8") as fh:
    world = json.load(fh)
if len(args) < 3 or args[0] != "-S":
    sys.exit(64)
conf = world.get(os.path.basename(args[1])) or {}
cmd = args[2]
if cmd == "list-panes":
    if conf.get("fail"):
        sys.stderr.write("no server running\n")
        sys.exit(1)
    sys.stdout.write("".join(line + "\n" for line in conf.get("panes", [])))
elif cmd == "list-clients":
    sys.stdout.write("".join(line + "\n" for line in conf.get("clients", [])))
elif cmd == "select-window":
    sys.exit(int(conf.get("select_rc", 0)))
else:
    sys.exit(2)
'''


def sid(n):
    """会話の id（uuid の形・n から決まる）。"""
    return "00000000-0000-4000-8000-%012d" % n


def ps_line(pid, ppid, tty, args, lstart=LSTART):
    """source_procs.PS_ARGV の 1 行の形（pid ppid tty lstart args）。"""
    return "%5d %5d %-8s %s     %s" % (pid, ppid, tty, lstart, args)


def live_of(pairs, kind="interactive", **extra):
    """[(pid, sid)] → 一覧の読み手の答え（source_claude_bg.parse_live を通した Live）。"""
    rows = []
    for pid, sess in pairs:
        row = {"kind": kind, "pid": pid, "sessionId": sess, "startedAt": 978000000000, "status": "idle",
               "cwd": "/fixture/1", "name": "s-1"}
        row.update(extra)
        rows.append(row)
    return source_claude_bg.parse_live(json.dumps(rows), at=0.0)


def pane(server_pid, start, pane_id, pane_pid, win, panes=1, size="140x37", dead=0, attached=1, session="main",
         zoomed=0, active=1):
    """list-panes -a -F office_hosts.PANE_FMT の 1 行（本体の書式の欄の並びのとおりに組む）。"""
    value = {"#{pid}": server_pid, "#{start_time}": start, "#{pane_id}": pane_id, "#{pane_pid}": pane_pid,
             "#{window_id}": win, "#{window_panes}": panes, "#{window_width}x#{window_height}": size,
             "#{pane_dead}": dead, "#{window_zoomed_flag}": zoomed, "#{pane_active}": active,
             "#{session_attached}": attached, "#{session_name}": session}
    return "\t".join(str(value[token]) for token in office_hosts.PANE_FMT.split("\t"))


def client(pid, tty, activity, session="main"):
    """list-clients -F office_hosts.CLIENT_FMT の 1 行。"""
    return "\t".join(str(v) for v in (pid, tty, activity, session))


class Counted(object):
    """呼ばれた回数を数える関数の包み（max_age・newer_than も控える）。"""

    def __init__(self, fn):
        self.fn, self.calls = fn, []

    def __call__(self, *args, **kw):
        self.calls.append(kw)
        return self.fn(*args, **kw)


class FakeTmuxWorld(object):
    """偽の tmux・生きたソケット・一時 HOME を 1 つの一時フォルダに置き、office_hosts をそこへ向ける（後始末は addCleanup）。"""

    def __init__(self, case, sockets=("claude",), live=None, tree=None, config=None, own_config=True):
        self.case = case
        self.base = Path(tempfile.mkdtemp(prefix="aioh-"))
        case.addCleanup(shutil.rmtree, str(self.base), True)
        self.sockdir = self.base / "s"
        self.sockdir.mkdir(mode=0o700)
        self.home = self.base / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.bindir = self.base / "bin"
        self.bindir.mkdir()
        (self.bindir / "fake_tmux.py").write_text(FAKE_TMUX_PY, encoding="utf-8")
        self.bin = self.bindir / "tmux"
        self.bin.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, self.bindir / "fake_tmux.py"),
                            encoding="utf-8")
        self.bin.chmod(0o755)
        self.world = {}
        self._write_world()
        self.listeners = {}
        case.addCleanup(self.close)
        for name in sockets:
            self.add_socket(name)
        env = {"OFFICE_HOME": str(self.home), "OFFICE_TMUX_DIR": str(self.sockdir)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        case.addCleanup(patcher.stop)
        for name in ("OFFICE_TMUX_BIN",):
            os.environ.pop(name, None)
        base_live = live or (lambda max_age=None, newer_than=None: live_of([]))

        def stamped(max_age=None, newer_than=None):
            """一覧の答えの時刻 at が 0.0（live_of の既定）なら、呼ばれた時刻（office_hosts の時計）で押す＝本物の読み手と同じ
            「照会を始めた時刻」。古い一覧を使い回した形を試すときは、試験が at を明示する。"""
            value = base_live(max_age=max_age, newer_than=newer_than)
            if value is not None and getattr(value, "at", None) == 0.0:
                value = value._replace(at=office_hosts._mono())
            return value
        self.live = Counted(stamped)
        self.tree = Counted(tree or (lambda: {}))
        self.config = config if config is not None else {"tmuxBin": str(self.bin)}
        sources = {"live": self.live, "tree": self.tree}
        if own_config:                    # 偽らないときは呼び手（office_server の load_config）の設定をそのまま使う
            sources["config"] = lambda: self.config
        prev = office_hosts.configure(**sources)
        case.addCleanup(office_hosts.configure, **prev)
        office_hosts._reset()
        case.addCleanup(office_hosts._reset)

    # ── ソケット ──
    def path(self, name):
        return self.sockdir / name

    def add_socket(self, name):
        """生きたソケット（connect は通る・中身は tmux ではない＝命令は偽の tmux が答える）。"""
        sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sk.bind(str(self.path(name)))
        sk.listen(64)
        stop = threading.Event()

        def drain():
            sk.settimeout(0.05)
            while not stop.is_set():
                try:
                    conn, _ = sk.accept()
                    conn.close()
                except (socket.timeout, OSError):
                    continue
        th = threading.Thread(target=drain, daemon=True)
        th.start()
        self.listeners[name] = (sk, stop, th)

    def dead_socket(self, name):
        """死んだソケット（ファイルだけ残る＝connect は断られる）。"""
        sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sk.bind(str(self.path(name)))
        sk.close()

    def close(self):
        for sk, stop, th in self.listeners.values():
            stop.set()
            th.join(1.0)
            sk.close()
        self.listeners = {}

    # ── 偽の tmux の答え ──
    def _write_world(self):
        (self.bindir / "world.json").write_text(json.dumps(self.world), encoding="utf-8")

    def set(self, name, **conf):
        """ソケットごとの答え: panes=[行]・clients=[行]・fail=True（list-panes が終了 1）・select_rc=n。"""
        self.world.setdefault(name, {}).update(conf)
        self._write_world()

    def log(self):
        p = self.bindir / "log.jsonl"
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    def argvs(self):
        return [entry["argv"] for entry in self.log()]

    def commands(self, name=None):
        """偽の tmux が受けた命令の名前の並び（name を渡せばそのソケットの分だけ）。"""
        return [a[2] for a in self.argvs() if len(a) > 2 and (name is None or os.path.basename(a[1]) == name)]

    def clear_log(self):
        p = self.bindir / "log.jsonl"
        if p.exists():
            p.unlink()

    # ── 台帳（試験は直に置く＝書くのは後の段の office_host_ops）──
    def write_ledger(self, windows=None, raw=None):
        folder = self.home / ".claude" / "office_hosts"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / "ledger.json"
        if raw is None:
            raw = json.dumps({"v": office_hosts.LEDGER_VERSION, "windows": windows or {}})
        path.write_text(raw, encoding="utf-8")
        path.chmod(0o600)
        return path


def tmux_path():
    found = shutil.which("tmux")
    return found if found and os.access(found, os.X_OK) else None


class Disposable(object):
    """本物の tmux の使い捨てのサーバー（一時フォルダの -S だけ）。本人のソケット（-L・既定）には触れない。"""

    def __init__(self, case, sockdir, name, home):
        self.bin = tmux_path()
        self.path = Path(sockdir) / name
        if not self.bin:
            raise unittest.SkipTest("tmux が無い")
        if not str(self.path).startswith(str(sockdir)) or len(str(self.path)) > 100:
            raise unittest.SkipTest("使い捨てのソケットの道筋が長すぎる")
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "en_US.UTF-8", "TERM": "dumb"}
        case.addCleanup(self.kill)

    def run(self, *args):
        return subprocess.run([self.bin, "-S", str(self.path)] + list(args), env=self.env, capture_output=True,
                              text=True, timeout=10)

    def start(self, session, *argv):
        return self.run("-f", "/dev/null", "new-session", "-d", "-s", session, "-x", "80", "-y", "24", *argv)

    def kill(self):
        if self.path.exists():
            self.run("kill-server")
            time.sleep(0.1)
            try:
                if stat.S_ISSOCK(os.lstat(str(self.path)).st_mode):
                    os.unlink(str(self.path))
            except OSError:
                pass
