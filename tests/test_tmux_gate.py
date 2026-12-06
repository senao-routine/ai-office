#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R142-S1-0: tmux へ字を作って送る命令を server/ に置かない門（正本= ~/.claude/plans/r142-r144-shared.md 4 節 #24 ①・
5 節の許可表の最後の行「send-keys・paste-buffer … 常に 0」）。

アプリが端末（のぞき窓・tmux の窓を含む）へ運ぶのは画面の人の打鍵だけ＝キー列を作って書く命令は 1 つも持たない。
grep: server/ の全ファイル（__pycache__ を除く・コメントと文字列も数える）に `send-keys`・`paste-buffer` の綴りが 0。

R142-S3a（PermissionTableTest）: 許可表（正本 5 節のこの段の行＝読み取りの 8 つと、本人のソケットへの select-window だけ）を
server/office_hosts.py の表と等号で持ち、呼び手を固定する:
  ・tmux の命令の名前（字のまま）は office_hosts.py にだけ・表の中だけ（ほかの server/ の物に 1 つも無い）
  ・tmux へ命令を出すのは office_hosts._tmux の 1 か所（office_proc.run_capture を呼ぶのはそこだけ・-S の道筋だけ・-L は使わない）
  ・_tmux を呼ぶ所の命令は表の字のまま（変数で渡さない）・select-window は select_window の中だけ
  ・select_window を呼ぶのは office_server._focus_tmux だけ → focus_terminal → Handler.do_POST（［ターミナルを前へ］の POST）だけ
  ・中継の配達員・MCP・出勤の口・ボスは office_hosts と /api/hosts を参照しない
  ・実行の時も、表の外の命令・修飾の無い宛先・型 A への select-window・-p の無い display-message・「#(」は tmux へ出ない
検査器が空振りしないことも写しの変異で確かめる。tmux へ書く関数の置き場（office_host_ops）・名前の集合の等号は R142-S3b-1 が足す。
"""
import ast
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(ROOT / "tests"))
import office_hosts as oh  # noqa: E402
from tmux_fixture import FakeTmuxWorld  # noqa: E402
# 字を作って端末へ送る tmux の命令（綴りのまま・大小は区別しない）
FORBIDDEN = ("send-keys", "paste-buffer")


def scan(root=SERVER, base=ROOT):
    """root の下の全ファイル（__pycache__ を除く）から禁止の綴りを探す。→ (見たファイルの一覧, [(base からの道筋, 行番号, 語)])。"""
    seen, hits = [], []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.relative_to(root).parts:
            continue
        seen.append(p)
        text = p.read_bytes().decode("utf-8", "replace").lower()
        for n, line in enumerate(text.splitlines(), 1):
            for word in FORBIDDEN:
                if word in line:
                    hits.append((str(p.relative_to(base)), n, word))
    return seen, hits


class TmuxGateTest(unittest.TestCase):
    def test_server_never_types_into_a_terminal(self):
        """server/ に send-keys・paste-buffer が 0（落ちたときはファイルと行番号と語だけを出す）。"""
        _, hits = scan()
        self.assertEqual(hits, [], "server/ に端末へ字を作って送る tmux の命令がある（正本 4 節 #24 ①・常に 0）")

    def test_the_scan_sees_the_server(self):
        """何も見ずに緑にならない: 本体・中継の配達員・端末・シェルの道具まで見ている。"""
        seen, _ = scan()
        names = {p.name for p in seen}
        for want in ("office_server.py", "relay_agent.py", "office_pty.py", "officectl.sh", "office_hosts.py"):
            self.assertIn(want, names, f"走査が {want} を見ていない")
        self.assertGreaterEqual(len(seen), 20)

    def test_the_scan_finds_the_words(self):
        """探す側が空振りしない: 一時のツリーに置いた綴り（大文字・コメント・文字列の中）を拾い、似た綴りと __pycache__ は拾わない。"""
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "a.py").write_text('run(["tmux", "SEND-KEYS", "-t", "x"])\n', encoding="utf-8")
            (root / "sub").mkdir()
            (root / "sub" / "b.sh").write_text("ok=1\n# tmux paste-buffer -t x\n", encoding="utf-8")
            (root / "c.py").write_text("ok = 'send keys'  # 綴りが違う\n", encoding="utf-8")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "d.py").write_text("send-keys\n", encoding="utf-8")
            _, hits = scan(root, base=root)
        self.assertEqual(hits, [("a.py", 1, "send-keys"), ("sub/b.sh", 2, "paste-buffer")])


# ── R142-S3a: 許可表と呼び手 ───────────────────────────────────────────────────────────
# tmux 3.x の命令の名前（字のまま・別名でない方）
TMUX_COMMANDS = frozenset((
    "attach-session", "bind-key", "break-pane", "capture-pane", "choose-buffer", "choose-client", "choose-tree",
    "clear-history", "clear-prompt-history", "clock-mode", "command-prompt", "confirm-before", "copy-mode",
    "customize-mode", "delete-buffer", "detach-client", "display-menu", "display-message", "display-popup",
    "display-panes", "find-window", "has-session", "if-shell", "join-pane", "kill-pane", "kill-server", "kill-session",
    "kill-window", "last-pane", "last-window", "link-window", "list-buffers", "list-clients", "list-commands",
    "list-keys", "list-panes", "list-sessions", "list-windows", "load-buffer", "lock-client", "lock-server",
    "lock-session", "move-pane", "move-window", "new-session", "new-window", "next-layout", "next-window",
    "paste-buffer", "pipe-pane", "previous-layout", "previous-window", "refresh-client", "rename-session",
    "rename-window", "resize-pane", "resize-window", "respawn-pane", "respawn-window", "rotate-window", "run-shell",
    "save-buffer", "select-layout", "select-pane", "select-window", "send-keys", "send-prefix", "server-access",
    "set-buffer", "set-environment", "set-hook", "set-option", "set-window-option", "show-buffer", "show-environment",
    "show-hooks", "show-messages", "show-options", "show-prompt-history", "show-window-options", "source-file",
    "split-window", "start-server", "suspend-client", "swap-pane", "swap-window", "switch-client", "unbind-key",
    "unlink-window", "wait-for"))
# 正本 5 節のこの段（R142-S3a）の行: 読み取りは型 A・本人のソケットの両方・書くのは本人が押した［ターミナルを前へ］の
# select-window を本人のソケットにだけ（型 A の列は「—」）。後の段が行を足すときは、ここと office_hosts の表を同じ commit で直す
READ_TABLE = ("list-sessions", "has-session", "list-panes", "list-windows", "list-clients",
              "display-message", "show-options", "show-environment")
WRITE_TABLE = {"select-window": ("user",)}
ALWAYS_ZERO = ("send-keys", "paste-buffer", "swap-window", "rename-session", "rename-window", "source-file", "kill-server")
WRITE_SITES = {"select-window": {"select_window"}}               # 書く命令を _tmux へ渡してよい関数（office_hosts の中）
CALLERS = {                                                       # 呼び手の閉じた集合（server/ 全体・(ファイル, 囲む関数)）
    "office_hosts.select_window": {("server/office_server.py", "_focus_tmux")},
    "office_hosts.focus_plan": {("server/office_server.py", "_focus_tmux")},
    "_focus_tmux": {("server/office_server.py", "focus_terminal")},
    "focus_terminal": {("server/office_server.py", "Handler.do_POST")},
}
NO_HOSTS = ("relay_agent.py", "mcp_office.py", "office_door.py", "office_boss.py")   # 地図にも /api/hosts にも触れない
HOSTS_REL = "server/office_hosts.py"


def _owners(tree):
    """各ノード → 囲む関数・クラスの名前の並び（"Handler.do_POST"・"_approve_remote.write_reply"・"<module>"）。"""
    out = {}

    def walk(node, path):
        for child in ast.iter_child_nodes(node):
            out[child] = ".".join(path) or "<module>"
            walk(child, path + [child.name] if isinstance(child, (ast.ClassDef, ast.FunctionDef,
                                                                     ast.AsyncFunctionDef)) else path)
    walk(tree, [])
    return out


def _callee(call):
    """呼び出しの名前: f(...) → "f"・mod.f(...) → "mod.f"・self.f(...) → "f"（それ以外は ""）。"""
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        return f.attr if f.value.id == "self" else "%s.%s" % (f.value.id, f.attr)
    return ""


def _server_sources():
    return [("server/" + p.name, p.read_text(encoding="utf-8")) for p in sorted(SERVER.glob("*.py"))]


def command_names(sources):
    """server/ の .py の字のまま（定数の文字列が命令の名前とちょうど同じ）の tmux の命令 → [(ファイル, 名前)]。"""
    hits = []
    for rel, text in sources:
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in TMUX_COMMANDS:
                hits.append((rel, node.value))
    return sorted(hits)


def tmux_call_problems(hosts_text):
    """office_hosts.py の中の _tmux の呼び出しと、子を起こす口の置き場の問題の一覧（空なら門を通る）。"""
    tree = ast.parse(hosts_text)
    owner = _owners(tree)
    allowed = set(READ_TABLE) | set(WRITE_TABLE)
    bad, spawns = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _callee(node)
            if name == "_tmux":
                cmd = node.args[1] if len(node.args) > 1 else None
                if not (isinstance(cmd, ast.Constant) and isinstance(cmd.value, str)):
                    bad.append("命令を字のままで渡していない（%s）" % owner[node])
                elif cmd.value not in allowed:
                    bad.append("表の外の命令 %s（%s）" % (cmd.value, owner[node]))
                elif cmd.value in WRITE_TABLE and owner[node] not in WRITE_SITES[cmd.value]:
                    bad.append("%s を %s から打つ" % (cmd.value, owner[node]))
            elif name.endswith("run_capture") or name in ("subprocess.run", "subprocess.Popen", "os.system"):
                spawns.append(owner[node])
        elif isinstance(node, ast.Constant) and node.value == "-L":
            bad.append("-L（名前でソケットを引く）を使っている")
    if spawns != ["_tmux"]:
        bad.append("子を起こす所が _tmux の 1 か所でない: %s" % spawns)
    tmux_fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_tmux"), None)
    if tmux_fn is None or not any(isinstance(n, ast.Constant) and n.value == "-S" for n in ast.walk(tmux_fn)):
        bad.append("_tmux が -S の道筋で宛先を決めていない")
    return bad


def callers(sources, names):
    """names の呼び出し（"office_hosts.select_window"・"_focus_tmux" の形）の呼び手 → {名前: {(ファイル, 囲む関数)}}。"""
    found = {name: set() for name in names}
    for rel, text in sources:
        tree = ast.parse(text)
        owner = _owners(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee(node) in found:
                found[_callee(node)].add((rel, owner[node]))
    return found


def hosts_references(sources):
    """NO_HOSTS の物が office_hosts・/api/hosts を参照している所（import・名前・属性・文字列）。"""
    hits = []
    for rel, text in sources:
        if rel.split("/")[-1] not in NO_HOSTS:
            continue
        for node in ast.walk(ast.parse(text)):
            if ((isinstance(node, ast.alias) and "office_hosts" in node.name)
                    or (isinstance(node, ast.Name) and node.id == "office_hosts")
                    or (isinstance(node, ast.Attribute) and node.attr in ("office_hosts", "select_window",
                                                                          "focus_plan", "_focus_tmux"))
                    or (isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and ("office_hosts" in node.value or "/api/hosts" in node.value))):
                hits.append(rel)
    return hits


class PermissionTableTest(unittest.TestCase):
    def test_table_is_the_canon_rows_for_this_stage(self):
        self.assertEqual(oh.READ_COMMANDS, READ_TABLE)
        self.assertEqual(oh.WRITE_COMMANDS, WRITE_TABLE)
        self.assertEqual(oh.TYPE_A_SOCKET, "aioffice")
        table = set(oh.READ_COMMANDS) | set(oh.WRITE_COMMANDS)
        self.assertLessEqual(table, TMUX_COMMANDS)
        self.assertFalse(table & set(ALWAYS_ZERO), "正本 5 節の「常に 0」の命令が表にある")
        self.assertEqual(set(oh.WRITE_COMMANDS["select-window"]), {"user"}, "型 A へ select-window を打たない")

    def test_command_names_live_only_in_office_hosts(self):
        hits = command_names(_server_sources())
        self.assertEqual({rel for rel, _ in hits}, {HOSTS_REL}, "tmux の命令の名前が office_hosts.py の外にある")
        self.assertLessEqual({name for _, name in hits}, set(READ_TABLE) | set(WRITE_TABLE))
        others = [p for p in SERVER.rglob("*") if p.is_file() and p.suffix != ".py"
                  and "__pycache__" not in p.relative_to(SERVER).parts]
        for p in others:
            text = p.read_bytes().decode("utf-8", "replace")
            self.assertEqual([c for c in TMUX_COMMANDS if c in text], [], f"{p.name} に tmux の命令の名前がある")

    def test_tmux_is_started_in_one_place_with_table_commands(self):
        self.assertEqual(tmux_call_problems((SERVER / "office_hosts.py").read_text(encoding="utf-8")), [])
        found = callers(_server_sources(), ("_tmux",))["_tmux"]
        self.assertEqual({rel for rel, _ in found}, {HOSTS_REL}, "office_hosts の外から _tmux を呼んでいる")

    def test_callers_are_pinned(self):
        self.assertEqual(callers(_server_sources(), tuple(CALLERS)), CALLERS)
        self.assertEqual(hosts_references(_server_sources()), [])

    def test_the_checkers_catch_mutations(self):
        hosts = (SERVER / "office_hosts.py").read_text(encoding="utf-8")
        server = _server_sources()
        tail = {
            "表の外の命令": '\n\ndef _x(p):\n    return _tmux(p, "kill-server")\n',
            "命令を変数で": '\n\ndef _x(p, c):\n    return _tmux(p, c)\n',
            "select-window を別の所から": '\n\ndef _x(p):\n    return _tmux(p, "select-window", "-t", "=s:@1")\n',
            "子を起こす口がもう 1 つ": '\n\ndef _x(a):\n    return office_proc.run_capture(a, 1, {})\n',
            "-L を使う": '\n\nNAMED = ("-L", "claude")\n',
        }
        for why, extra in tail.items():
            with self.subTest(why):
                self.assertTrue(tmux_call_problems(hosts + extra), why)
        more = [("server/office_server.py", "X = 'new-window'\n")]
        self.assertNotEqual({rel for rel, _ in command_names(server + more)}, {HOSTS_REL})
        sneaky = [("server/office_server.py", "def other():\n    office_hosts.select_window('s', {})\n")]
        self.assertNotEqual(callers(server + sneaky, tuple(CALLERS)), CALLERS)
        relay = [("server/relay_agent.py", "import office_hosts\n")]
        self.assertEqual(hosts_references(relay), ["server/relay_agent.py"])
        self.assertEqual(hosts_references([("server/mcp_office.py", "U = '/api/hosts'\n")]), ["server/mcp_office.py"])

    def test_refused_at_run_time(self):
        """実行の時も、表の外・修飾の無い宛先・型 A への select-window・-p の無い display-message・「#(」は tmux へ出ない。"""
        w = FakeTmuxWorld(self, sockets=("main", "aioffice"))
        user, own = w.path("main"), w.path("aioffice")
        refused = [
            (user, "kill-server"), (user, "new-window", "-d"), (user, "send-keys", "-t", "%1", "x"),
            (user, "selectw", "-t", "=main:@1"), (user, "ls"),
            (user, "select-window", "-t", "@1"), (user, "select-window", "-t", "main:@1"),
            (user, "select-window", "-t", "=main:%1"), (user, "select-window", "-t", "=main:@1", "-n"),
            (user, "select-window", "-t", "=main:@1\n"), (user, "select-window"),
            (own, "select-window", "-t", "=aio-1:@0"),
            (user, "display-message", "#{pid}"), (user, "list-panes", "-a", "-F", "#(id)"),
            (w.base / "main", "list-panes", "-a"), (pathlib.Path("/tmp/elsewhere/main"), "list-panes"),
        ]
        for path, *cmd in refused:
            with self.subTest(cmd=cmd, path=os.path.basename(str(path))):
                self.assertEqual(oh._tmux(path, *cmd), (None, ""))
        self.assertEqual(w.argvs(), [], "断るはずの命令が tmux へ出た")
        self.assertEqual(oh._tmux(user, "list-panes", "-a", "-F", "#{pane_id}")[0], 0)
        self.assertEqual(oh._tmux(user, "select-window", "-t", "=main:@1")[0], 0)
        self.assertIsNotNone(oh._tmux(own, "display-message", "-p", "#{pid}")[0])
        self.assertEqual([a[2:] for a in w.argvs()], [["list-panes", "-a", "-F", "#{pane_id}"],
                                                      ["select-window", "-t", "=main:@1"],
                                                      ["display-message", "-p", "#{pid}"]])
        for argv in w.argvs():
            self.assertEqual(argv[:2], ["-S", argv[1]])
            self.assertTrue(argv[1].startswith(str(w.sockdir)))


if __name__ == "__main__":
    unittest.main()
