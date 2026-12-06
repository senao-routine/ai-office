# -*- coding: utf-8 -*-
"""R143-S1a-2: 「ボスの出力から指示の投函・許可へ、人の操作なしに届く道が 1 本も無い」の門。契約の正本= docs/boss.md・
変異の表= .claude/rules/boss.md。

  G1 持ち物の表: office_boss.HOST_KEYS と office_server._boss_host の鍵が閉じた集合で一致・持ち物から辿れる関数に
     投函・許可・雇用・端末・回答の関数が無い・名簿の写しに本文の鍵が無い・attach は表の外の持ち物を断る
  G2 静的（AST）: office_boss.py の import は許可リストだけ・office_common の名前は表だけ・子を起こす口が無い・
     書き込みは決まった 1 関数だけ・禁止の文字列が無い・import の時に何も作らない（検査器が空振りしないことも確かめる）
  G6 中継・MCP・office_json: _ALLOW_TOP は今の集合と等号・boss の鍵は中継に出ない・relay_agent／mcp_office／office_door は
     ボスを参照しない・office_json に boss の鍵が無い
  G7 呼び元の閉じた集合: post_instruction・write_approval_reply・hire_session・answer_bot の呼び元と、relay_agent・
     mcp_office が office.<名前> で参照する名前の集合を、今の集合へ等号で固定する（office_door は office_server を読まない）
  G8 /api/boss/ の門: POST は全部 Origin 必須（_STRICT_POST）・GET は loopback＋X-Office-Local・自由文を受けない・
     ai:true は断る・投函と許可の置き場は 1 バイトも変わらない・OFFICE_BOSS=0 で口は disabled・本物の daemon（空きポート）で 1 往復
一時 HOME だけを使う（本物の ~/.claude と本番 4780 には触らない）。
"""
import ast
import http.client
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"
BOSS_SRC = SERVER / "office_boss.py"
OFFICE_SRC = SERVER / "office_server.py"
SECRET = "PRIVATE_BODY_TEXT"

# ── G1 ────────────────────────────────────────────────────────────────────────────
# 計画の持ち物の表（13 個まで）。渡すのはそのうちの 11 個（R143-S1a-3 で表の notify・session_meta、R143-S2a で reply_tail を
# 足した・足すときは設計の回へ・ここも同じ commit で直す）
DESIGNED_HOST = frozenset({"now", "lang", "config", "write_boss_config", "office", "finished", "reply_tail",
                           "session_meta", "codex_bin", "child_env", "codex_gauge", "notify", "home"})
HOST_NOW = frozenset({"now", "lang", "home", "config", "write_boss_config", "office", "finished", "codex_gauge",
                      "notify", "session_meta", "reply_tail"})
# 持ち物から辿れてはいけない関数（投函・許可・雇用・端末・回答・登録・遠隔実行）
FORBIDDEN_FUNCS = frozenset({"post_instruction", "write_approval_reply", "hire_session", "answer_bot", "focus_terminal",
                             "launch_claude", "add_project", "pick_folder", "_action_exec", "term_spec", "door_bot_post",
                             "_approve_remote", "_approve_remote_set", "_approve_enroll", "new_device", "revoke_device",
                             "rekey_allow", "_pair_rekey", "set_office_key", "save_templates", "_dialog_sealed"})
FORBIDDEN_ATTRS = {
    "office_door": {"answer", "instruct", "ask", "add_bot", "remove_bot", "set_muted", "withdraw", "checkin", "report", "inbox"},
    "office_actions": {"start_action", "kill_running", "save_recipes", "register_result", "reserve_result", "finish_result"},
    "office_approve": {"approve", "set_remote", "remote_set", "enroll", "enroll_local", "revoke_key", "extend_key",
                       "new_ticket", "mark_seen"},
}
FORBIDDEN_MODULES = ("office_pty", "office_host_ops", "office_proc")
BODY_KEYS = ("lastSaid", "lastOrder", "feed", "target", "cwd", "branch", "work", "questionOptions", "stuckTool",
             "aiTitle", "sessions", "detail", "bg")

# ── G2 ────────────────────────────────────────────────────────────────────────────
# R143-S2b: hashlib を足した（下書きの id＝計画 §3.7 の sha1(会話の id | 返事の sha | 型)・文の sha＝drafts_state.json に文の代わりに残す。
# 純粋な計算だけ＝ファイル・通信・子を起こす口を持たない）
ALLOWED_IMPORTS = frozenset({"json", "math", "os", "re", "stat", "sys", "tempfile", "threading", "time", "unicodedata",
                             "pathlib", "office_common", "hashlib"})
COMMON_NAMES = frozenset({"file_flock"})
FORBIDDEN_IMPORTS = ("office_server", "office_door", "office_actions", "office_approve", "office_pty", "office_host_ops",
                     "office_proc", "relay_agent", "mcp_office", "socket", "urllib", "http", "ssl", "subprocess", "pty",
                     "multiprocessing", "importlib", "ctypes", "signal")
FORBIDDEN_BUILTINS = frozenset({"open", "eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals",
                                "locals", "vars", "input", "breakpoint"})
CHILD_OS = re.compile(r"(system|popen|fork|forkpty|exec\w*|spawn\w*|posix_spawn\w*|kill|killpg|startfile|register_at_fork)")
SYS_ATTRS = frozenset({"path", "stderr"})
# 正本の 4 節 #24 ③ と同じ文言（ボスは /api/term・/api/host/ を呼ばない）＋投函・許可の置き場と口
FORBIDDEN_TEXT = ("office_inbox", "office_approvals", "reply.json", "/api/instruct", "/api/hire", "/api/approval",
                  "/api/term", "/api/host/", "X-Office-Local")
# 書く・作る呼び出しの置き場（ここに無い関数で呼べば赤）
WRITE_SITES = {("os", "write"): {"_atomic_write"}, ("os", "fchmod"): {"_atomic_write"}, ("os", "replace"): {"_atomic_write"},
               ("os", "unlink"): {"_atomic_write"}, ("tempfile", "mkstemp"): {"_atomic_write"},
               ("os", "chmod"): {"_folder"}, ("*", "mkdir"): {"_folder"}, ("office_common", "file_flock"): {"_rmw"},
               ("os", "open"): {"_read"}}
WRITE_ATTRS_OS_ONLY = frozenset({"write", "fchmod", "replace", "unlink", "chmod", "open"})
NEVER_ATTRS = frozenset({"rename", "remove", "makedirs", "removedirs", "rmdir", "truncate", "ftruncate", "symlink", "link",
                         "symlink_to", "hardlink_to", "write_text", "write_bytes", "touch", "rmtree", "copyfile", "copy2",
                         "copytree", "move", "NamedTemporaryFile", "TemporaryFile", "SpooledTemporaryFile", "mkdtemp",
                         "TemporaryDirectory", "dump", "chown", "lchown", "lchmod", "utime", "mkfifo", "mknod",
                         "atomic_write_json", "try_flock"})

# ── G6・G7 ────────────────────────────────────────────────────────────────────────
ALLOW_TOP_NOW = frozenset({"officeName", "employees", "roster", "history", "today", "generatedAt", "setup", "actions",
                           "relay", "res", "templates", "launchable", "lang", "avatarMode", "counts", "tasks", "v",
                           "sources", "events", "growth", "macActive"})
DELIVERY = ("post_instruction", "write_approval_reply", "hire_session", "answer_bot")
CALLERS_NOW = {
    "post_instruction": [("server/mcp_office.py", "_tool_instruct"), ("server/office_server.py", "Handler.do_POST"),
                         ("server/relay_agent.py", "_deliver_door"), ("server/relay_agent.py", "_process_items"),
                         ("server/relay_agent.py", "_process_items")],
    "write_approval_reply": [("server/office_server.py", "Handler.do_POST"),
                             ("server/office_server.py", "_approve_remote.write_reply"),
                             ("server/relay_agent.py", "_process_items"), ("server/relay_agent.py", "_process_items")],
    "hire_session": [("server/office_server.py", "Handler.do_POST"), ("server/office_server.py", "_action_exec")],
    "answer_bot": [("server/office_server.py", "Handler.do_POST")],
}
OFFICE_ATTRS_NOW = {
    "relay_agent.py": frozenset({"ASK_GRACE", "DATA", "OC_OUTBOX", "_ASYNC_RES", "_HOME", "_install_ts_logging",
                                 "clean_ask_questions", "load_devices", "mark_device_used", "office_door", "office_json",
                                 "office_lang", "pending_approval", "pending_approvals", "post_instruction",
                                 "set_relay_usage", "sign_envelope", "verify_envelope", "write_approval_reply"}),
    "mcp_office.py": frozenset({"ASSETS", "DATA", "PROJECTS", "_HOME", "_load_daily_stats", "_notification_digest",
                                "office_json", "office_lang", "post_instruction"}),
    "office_door.py": frozenset(),
}


def _owners(tree):
    """各ノード → 包む関数（クラスは「クラス名.関数名」）。モジュールの直下は <module>。"""
    out = {}

    def visit(node, chain):
        for child in ast.iter_child_nodes(node):
            here = chain
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                here = chain + [child.name]
            out[child] = ".".join(here) if here else "<module>"
            visit(child, here)

    visit(tree, [])
    return out


def _fn_owner(owners, node):
    """書き込みの置き場の判定用: いちばん内側の関数の名前（入れ子のラムダは外の関数に数える）。"""
    return owners.get(node, "<module>").split(".")[-1]


def boss_violations(text):
    """office_boss.py の静的な門（G2）。破った所の短い説明の一覧（空なら合格）。"""
    tree = ast.parse(text)
    owners = _owners(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS:
                    out.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if node.level or top not in ALLOWED_IMPORTS:
                out.append(f"from {node.module} import")
            elif top == "office_common":
                out += [f"office_common.{a.name}" for a in node.names if a.name not in COMMON_NAMES]
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_BUILTINS:
            out.append(f"builtin {node.id}")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            base, attr = node.value.id, node.attr
            if base == "office_common" and attr not in COMMON_NAMES:
                out.append(f"office_common.{attr}")
            if base == "os" and CHILD_OS.fullmatch(attr):
                out.append(f"os.{attr}")
            if base == "sys" and attr not in SYS_ATTRS:
                out.append(f"sys.{attr}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            out += [f"text {word}" for word in FORBIDDEN_TEXT if word in node.value]
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "host":
            key = node.slice.value if isinstance(node.slice, ast.Constant) else None   # Python 3.9＋の形
            if not isinstance(key, str) or key not in HOST_NOW:
                out.append(f"host[{key!r}]")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            func = node.func
            base = func.value.id if isinstance(func.value, ast.Name) else "*"
            attr, where = func.attr, _fn_owner(owners, node)
            if attr in NEVER_ATTRS:
                out.append(f"call {base}.{attr}")
            if attr in WRITE_ATTRS_OS_ONLY and base != "os":
                out.append(f"call {base}.{attr}")
            for (want_base, want_attr), allowed in WRITE_SITES.items():
                if attr == want_attr and want_base in ("*", base) and where not in allowed:
                    out.append(f"{base}.{attr} in {where}")
    return out


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _tree_snapshot(root):
    """フォルダの下の全部（道筋 → 中身の bytes。フォルダは None）。"""
    out = {}
    for path in sorted(pathlib.Path(root).rglob("*")):
        rel = str(path.relative_to(root))
        out[rel] = None if path.is_dir() else path.read_bytes()
    return out


# ── G2 ────────────────────────────────────────────────────────────────────────────

class StaticGateTest(unittest.TestCase):
    """G2: office_boss.py の AST（import・名前・子を起こす口・書き込みの置き場・文字列）。"""

    def test_boss_source_passes(self):
        self.assertEqual(boss_violations(BOSS_SRC.read_text(encoding="utf-8")), [])

    def test_imports_are_exactly_the_allow_list(self):
        tree = ast.parse(BOSS_SRC.read_text(encoding="utf-8"))
        tops = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                tops |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                tops.add((node.module or "").split(".")[0])
        self.assertEqual(tops, ALLOWED_IMPORTS)                     # 足すときはここも直す（設計の回へ）
        self.assertEqual([m for m in FORBIDDEN_IMPORTS if m in tops], [])
        boss = _load("office_boss_gate_t", BOSS_SRC)
        self.assertEqual(boss.COMMON_NAMES, COMMON_NAMES)
        self.assertEqual(boss.HOST_KEYS, HOST_NOW)

    def test_the_checker_catches_each_mutation(self):
        """検査器が空振りしない: 守りを 1 つずつ外した写しは必ず赤（ファイルは変えない・写しの文字列だけ）。"""
        src = BOSS_SRC.read_text(encoding="utf-8")
        mutations = {
            "禁止の import（socket）": "import socket\n",
            "office_server を import": "import office_server\n",
            "子を起こす口（subprocess）": "import subprocess\n",
            "子を起こす口（os.system）": "def _x():\n    os.system('true')\n",
            "子を起こす口（os.posix_spawn）": "def _x():\n    os.posix_spawn('/bin/true', ['true'], {})\n",
            "許可の外の office_common の名前": "def _x():\n    return office_common.atomic_write_json\n",
            "from office_common の名前": "from office_common import tail_lines\n",
            "名前で引く（getattr）": "def _x():\n    return getattr(os, 'system')\n",
            "sys.modules": "def _x():\n    return sys.modules\n",
            "書き込みの置き場の外": "def _x():\n    os.replace('a', 'b')\n",
            "Path へ直接書く": "def _x(p):\n    p.write_text('x')\n",
            "投函の口の文字列": "_X = '/api/instruct'\n",
            "許可の置き場の文字列": "_X = 'office_approvals'\n",
            "表の外の持ち物": "def _x(host):\n    return host['post_instruction']()\n",
        }
        for label, extra in mutations.items():
            with self.subTest(label):
                self.assertNotEqual(boss_violations(src + "\n" + extra), [], f"{label} を見逃した")

    def test_import_creates_nothing(self):
        """import の時に何も作らない（フォルダ・ファイル・スレッド）＝中継と MCP のプロセスで読まれても何も起きない。"""
        home = pathlib.Path(tempfile.mkdtemp(prefix="boss_import_"))
        self.addCleanup(shutil.rmtree, home, True)
        code = ("import sys, threading\nsys.path.insert(0, sys.argv[1])\nn = threading.active_count()\n"
                "import office_boss\nprint(threading.active_count() - n, office_boss.attached({}))\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("OFFICE_")}
        env.update(HOME=str(home), OFFICE_HOME=str(home))
        done = subprocess.run([sys.executable, "-I", "-c", code, str(SERVER)], env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr), (0, "0 False", ""))
        self.assertEqual(list(home.iterdir()), [])


# ── G7 ────────────────────────────────────────────────────────────────────────────

def _py_sources():
    for folder in ("server", "tools", "hooks"):
        base = ROOT / folder
        if base.is_dir():
            yield from sorted(p for p in base.rglob("*.py") if "vendor" not in p.parts)


def delivery_callers(sources):
    """投函・許可・雇用・回答の 4 関数を参照する所: 関数 → [(ファイル, 包む関数)]（def そのものは数えない）。"""
    found = {name: [] for name in DELIVERY}
    for rel, text in sources:
        tree = ast.parse(text)
        owners = _owners(tree)
        for node in ast.walk(tree):
            name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
            if name in found:
                found[name].append((rel, owners.get(node, "<module>")))
            elif isinstance(node, ast.alias) and node.name.split(".")[-1] in found:
                found[node.name.split(".")[-1]].append((rel, "<import>"))
    return {name: sorted(v) for name, v in found.items()}


def office_attrs(text):
    """office_server を指す名前（import office_server [as x]）で参照する属性の集合と、そうでない使い方の一覧。"""
    tree = ast.parse(text)
    aliases, bad = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases |= {a.asname or a.name for a in node.names if a.name == "office_server"}
        elif isinstance(node, ast.ImportFrom) and node.module == "office_server":
            bad.append("from office_server import")
    attrs, parents = set(), {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in aliases:
            parent = parents.get(node)
            if isinstance(parent, ast.Attribute) and parent.value is node:
                attrs.add(parent.attr)
            else:
                bad.append(f"bare {node.id}")                  # 渡す・getattr に入れる＝字面の検査をすり抜ける
        elif isinstance(node, ast.Constant) and node.value == "office_server":
            bad.append("text office_server")
    return attrs, bad


class CallerGateTest(unittest.TestCase):
    """G7: 呼び元の閉じた集合（増えたら赤＝新しい投函口は設計の回へ）。"""

    def sources(self):
        return [(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")) for p in _py_sources()]

    def test_delivery_callers_are_pinned(self):
        self.assertEqual(delivery_callers(self.sources()), {k: sorted(v) for k, v in CALLERS_NOW.items()})
        self.assertEqual(len(CALLERS_NOW["post_instruction"]), 5)       # /api/instruct 1・中継 3・MCP 1

    def test_office_attribute_sets_are_pinned(self):
        for name, want in OFFICE_ATTRS_NOW.items():
            with self.subTest(name):
                attrs, bad = office_attrs((SERVER / name).read_text(encoding="utf-8"))
                self.assertEqual((attrs, bad), (set(want), []))

    def test_the_checkers_catch_mutations(self):
        extra = ("server/new_lane.py", "import office_server as office\n\ndef relay_more(s, t):\n"
                 "    return office.post_instruction(s, t, src='relay')\n")
        self.assertNotEqual(delivery_callers(self.sources() + [extra]),
                            {k: sorted(v) for k, v in CALLERS_NOW.items()})
        relay = (SERVER / "relay_agent.py").read_text(encoding="utf-8")
        for label, more in (("端末の関数", "\n\ndef _x():\n    return office.focus_terminal('s')\n"),
                            ("ボスの参照", "\n\ndef _x():\n    return office.office_boss.brief()\n"),
                            ("名前で引く", "\n\ndef _x():\n    return getattr(office, 'hire_session')\n")):
            with self.subTest(label):
                attrs, bad = office_attrs(relay + more)
                self.assertTrue(attrs != OFFICE_ATTRS_NOW["relay_agent.py"] or bad, label)


# ── G6 ────────────────────────────────────────────────────────────────────────────

class RelayGateTest(unittest.TestCase):
    """G6: ボスのまとめは中継・MCP・office_json に載らない。"""

    @classmethod
    def setUpClass(cls):
        cls.ra = _load("relay_agent_boss_gate_t", SERVER / "relay_agent.py")

    def test_allow_top_is_pinned_with_equality(self):
        self.assertEqual(self.ra._ALLOW_TOP, ALLOW_TOP_NOW)
        self.assertNotIn("boss", self.ra._ALLOW_TOP)

    def test_boss_key_never_reaches_the_relay(self):
        office = {"v": 2, "employees": [], "roster": [], "counts": {"working": 0, "waiting": 0, "resting": 0},
                  "boss": {"prose": [SECRET], "counts": {"finished": 3}}}
        out = self.ra._redact_office_for_relay(office)
        self.assertNotIn("boss", out)
        self.assertNotIn(SECRET, json.dumps(out, ensure_ascii=False))
        self.assertIn("boss", office)                                  # 入力は書き換えない（R116-S0）

    def test_relay_mcp_and_door_do_not_reference_the_boss(self):
        for name in ("relay_agent.py", "mcp_office.py", "office_door.py"):
            with self.subTest(name):
                tree = ast.parse((SERVER / name).read_text(encoding="utf-8"))
                hits = [n for n in ast.walk(tree)
                        if (isinstance(n, ast.alias) and "office_boss" in n.name)
                        or (isinstance(n, ast.Name) and n.id == "office_boss")
                        or (isinstance(n, ast.Attribute) and n.attr == "office_boss")
                        or (isinstance(n, ast.Constant) and isinstance(n.value, str)
                            and ("office_boss" in n.value or "/api/boss" in n.value))]
                self.assertEqual(hits, [])


# ── G1・G8（office_server をこの場で読む・一時 HOME）─────────────────────────────────────

class _Office(unittest.TestCase):
    ENV = {}

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="boss_gate_")
        cls.addClassCleanup(tmp.cleanup)
        cls.home = pathlib.Path(tmp.name)
        (cls.home / ".claude").mkdir()
        cls.config = cls.home / "office_config.json"
        cls.config.write_text('{"projects": {}, "lang": "ja", "officeName": "Gate"}\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(cls.home), "OFFICE_DATA": str(cls.home), "OFFICE_CONFIG": str(cls.config),
            "OFFICE_LANG": "ja", "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_TIMELINE": "0",
            "OFFICE_FAKE_MAC_IDLE": "0", "OFFICE_FAKE_NOTIFY": str(cls.home / "notify.log"),
            "OFFICE_FAKE_CONFIRM": "deny", "OFFICE_OPENCLAW_FIXTURE": str(cls.home / "missing-openclaw.json"),
            **cls.ENV})
        env.start()
        cls.addClassCleanup(env.stop)
        os.environ.pop("OFFICE_BOSS", None)
        os.environ.pop("OFFICE_BOSS_AI", None)
        cls.office = _load(f"office_server_boss_gate_{cls.__name__}", OFFICE_SRC)
        cls.boss = cls.office.office_boss
        cls.addClassCleanup(cls.boss.detach)

    def setUp(self):
        self.boss.detach()
        self.office._boss()                                             # 本物の持ち物で付ける
        self.boss.attach(self.office._BOSS_HOST, spawn=lambda fn: fn())  # 同じ持ち物のまま、裏の作り直しを同期に（決定的に）

    def call(self, method, path, body=None, headers=None, client="127.0.0.1"):
        """Handler をその場で 1 回回す（ポートを取らない）。headers の値 None はその見出しを外す。"""
        raw = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        hd = {"Host": "127.0.0.1:4780", "X-Office-Local": "1", "Origin": "http://127.0.0.1:4780",
              "Content-Type": "application/json", "Content-Length": str(len(raw))}
        for k, v in (headers or {}).items():
            if v is None:
                hd.pop(k, None)
            else:
                hd[k] = v
        msg = http.client.HTTPMessage()
        for k, v in hd.items():
            msg[k] = v
        h = self.office.Handler.__new__(self.office.Handler)
        h.path, h.command, h.request_version = path, method, "HTTP/1.1"
        h.requestline = f"{method} {path} HTTP/1.1"
        h.client_address = (client, 50000)
        h.headers, h.rfile, h.wfile = msg, io.BytesIO(raw), io.BytesIO()
        (h.do_POST if method == "POST" else h.do_GET)()
        head, _, rest = h.wfile.getvalue().partition(b"\r\n\r\n")
        code = int(head.split(b"\r\n", 1)[0].split()[1])
        try:
            out = json.loads(rest) if rest else None
        except ValueError:
            out = None
        return code, out


def host_function_names(text):
    """office_server の _boss_host が返す dict の鍵と、値に出てくる名前（と木）。"""
    tree = ast.parse(text)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_boss_host")
    ret = next(n for n in ast.walk(fn) if isinstance(n, ast.Return))
    assert isinstance(ret.value, ast.Dict)
    keys = {k.value for k in ret.value.keys}
    names = {n.id for v in ret.value.values for n in ast.walk(v) if isinstance(n, ast.Name)}
    return keys, names, tree


def host_reach(text):
    """持ち物の関数から（名前で）辿れる office_server の関数の閉包と、そこで禁じた物: (閉包, 禁じた関数, 禁じた (モジュール, 属性))。"""
    _, names, tree = host_function_names(text)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    seen, todo = set(), [n for n in names if n in funcs]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo += [n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name) and n.id in funcs and n.id not in seen]
    attrs = {(n.value.id, n.attr) for name in seen for n in ast.walk(funcs[name])
             if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    bad_attrs = sorted(a for a in attrs if a[0] in FORBIDDEN_MODULES or a[1] in FORBIDDEN_ATTRS.get(a[0], ()))
    return seen, sorted(seen & FORBIDDEN_FUNCS), bad_attrs


class HostGateTest(_Office):
    """G1: 持ち物の表（閉じた集合）と、そこから辿れる物。"""

    def test_server_host_is_the_closed_set(self):
        self.assertEqual(self.boss.HOST_KEYS, HOST_NOW)
        self.assertLessEqual(HOST_NOW, DESIGNED_HOST)
        keys, _, _ = host_function_names(OFFICE_SRC.read_text(encoding="utf-8"))
        self.assertEqual(keys, HOST_NOW)
        self.assertEqual(set(self.office._boss_host()), HOST_NOW)
        self.assertTrue(self.boss.attached(self.office._BOSS_HOST))

    def test_host_reach_has_no_delivery_approval_hire_terminal_or_answer(self):
        """持ち物の関数から（名前で）辿れる office_server の関数の閉包に、投函・許可・雇用・端末・回答の関数が無い。"""
        seen, funcs, attrs = host_reach(OFFICE_SRC.read_text(encoding="utf-8"))
        self.assertIn("office_json", seen)                               # 拾い手が空振りしていない
        self.assertTrue({"_boss_notify", "notify_mac", "_boss_session_meta"} <= seen)   # R143-S1a-3 の持ち物も辿っている
        self.assertIn("_boss_reply_tail", seen)                          # R143-S2a の持ち物も辿っている
        self.assertEqual((funcs, attrs), ([], []))

    def test_the_reach_checker_catches_the_added_members(self):
        """R143-S1a-3・S2a で足した持ち物（notify・session_meta・reply_tail）の変異: 写しの文字列で、それぞれから投函・許可へ
        辿れるようにすると赤。"""
        src = OFFICE_SRC.read_text(encoding="utf-8")
        mutations = {
            "notify から投函": ('def _boss_notify(title, body, quiet=False):\n',
                             'def _boss_notify(title, body, quiet=False):\n    post_instruction("s", body, src="local")\n'),
            "session_meta から許可": ('def _boss_session_meta(what, now, arg):\n',
                                   'def _boss_session_meta(what, now, arg):\n'
                                   '    write_approval_reply("s", "allow", src="local", ask_id=None)\n'),
            "session_meta から端末": ('def _boss_session_meta(what, now, arg):\n',
                                   'def _boss_session_meta(what, now, arg):\n    office_pty.list_public()\n'),
            "reply_tail から投函": ('def _boss_reply_tail(sid):\n',
                                 'def _boss_reply_tail(sid):\n    post_instruction(sid, "続けて", src="local")\n'),
        }
        for label, (old, new) in mutations.items():
            with self.subTest(label):
                self.assertEqual(src.count(old), 1, label)
                _seen, funcs, attrs = host_reach(src.replace(old, new))
                self.assertTrue(funcs or attrs, f"{label} を見逃した")

    def test_the_office_copy_has_no_body(self):
        """名簿の写し（持ち物 office）に本文・パス・問いの文の鍵が無い（問いは有無だけ）。"""
        row = {"session": "s-1", "vendor": "claude", "state": "waiting", "kind": "said", "age": 5, "approvalMin": 2,
               "question": SECRET, "lastSaid": SECRET, "lastOrder": SECRET, "feed": [SECRET], "target": SECRET,
               "cwd": "/x/" + SECRET, "branch": SECRET, "title": "T", "disp": "D", "projectId": "0123456789ab",
               "ask": {"tool": "Bash", "kind": "permission", "title": SECRET, "options": [SECRET], "min": 2,
                       "questions": [{"q": SECRET}]},
               "err": {"k": "api", "ago": 3, "text": SECRET}, "work": {"now": [SECRET]}, "sessions": [{"session": SECRET}]}
        fake = {"roster": [row], "employees": [row], "res": {"sevenDay": 50, "staleSec": 10, "account": SECRET}}
        with mock.patch.object(self.office, "office_json", return_value=fake):
            copy = self.office._boss_office()
        self.assertNotIn(SECRET, json.dumps(copy, ensure_ascii=False))
        for r in copy["roster"] + copy["employees"]:
            self.assertFalse(set(r) & set(BODY_KEYS), r)
            self.assertIs(r["question"], True)
            self.assertEqual(r["ask"], {"tool": "Bash", "kind": "permission", "min": 2})
            # R143-S1a-3: 夜の控えの印は sid の SHA-1 の先頭 8 桁（sid の全体・頭ではない）・名簿の側の返事待ち・消音の印
            self.assertEqual(r["sid8"], self.office.office_timeline.sid8("s-1"))
            self.assertRegex(r["sid8"], r"^[0-9a-f]{8}$")
            self.assertEqual((r["rosterFinished"], r["quiet"]), (False, False))
        self.assertEqual(copy["res"], {"sevenDay": 50, "staleSec": 10})

    def test_attach_refuses_an_extra_member(self):
        host = dict(self.office._boss_host(), post_instruction=self.office.post_instruction)
        with self.assertRaises(ValueError):
            self.boss.attach(host)

    def test_brief_is_not_in_office_json(self):
        code, brief = self.call("GET", "/api/boss/brief")
        self.assertEqual(code, 200)
        self.assertTrue(self.call("GET", "/api/boss/brief")[1]["ok"])
        office = self.office.office_json()
        self.assertNotIn("boss", office)
        self.assertNotIn("boss", json.dumps(sorted(office)))


class BossRouteGateTest(_Office):
    """G8: /api/boss/ の門（POST は Origin 必須・GET は loopback＋X-Office-Local・自由文を受けない・ai:true は断る）。"""

    def boss_tree(self):
        folder = self.home / ".claude" / "office_boss"
        return _tree_snapshot(folder) if folder.exists() else {}

    def delivery_tree(self):
        return {name: _tree_snapshot(self.home / ".claude" / name) if (self.home / ".claude" / name).exists() else None
                for name in ("office_inbox", "office_approvals", "office_door")}

    def test_get_brief_needs_loopback_and_the_local_header(self):
        # R143-S2a: report も・R143-S2b: drafts も同じ門（loopback＋X-Office-Local）
        for path in ("/api/boss/brief", "/api/boss/report", "/api/boss/drafts"):
            with self.subTest(path):
                self.assertEqual(self.call("GET", path, headers={"X-Office-Local": None})[0], 403)
                self.assertEqual(self.call("GET", path, client="10.0.0.2")[0], 403)
                self.assertEqual(self.call("GET", path, headers={"Origin": "https://evil.example"})[0], 403)
                self.assertEqual(self.call("GET", path, headers={"Host": "evil.example"})[0], 403)
        self.boss.detach()                                                  # 作り直しの前（warming）から数え直す
        self.boss.attach(self.office._BOSS_HOST, spawn=lambda fn: fn())
        code, out = self.call("GET", "/api/boss/report", headers={"Origin": None})
        self.assertEqual((code, out["why"]), (200, "warming"))              # まとめがまだ無い＝report も brief と同じ答え
        code, out = self.call("GET", "/api/boss/brief")
        self.assertEqual((code, out["ok"], out["schedule"]["am"], out["schedule"]["amFrom"]), (200, True, "07:00", "default"))
        self.assertRegex(out["schedule"]["pm"], r"^\d\d:\d\d$")                # 一時 HOME＝最初の発話の記録が無い（夕は設定の試験が動かす）
        code, report = self.call("GET", "/api/boss/report")
        self.assertEqual((code, report["ok"], report["proposals"]), (200, True, {}))   # 返事待ちが居ない＝提案は空
        self.assertEqual({k: v for k, v in report.items() if k != "proposals"}, out)    # report＝まとめ＋proposals
        code, drafts = self.call("GET", "/api/boss/drafts")
        self.assertEqual((code, drafts), (200, {"v": 1, "ok": True, "at": out["at"], "on": True, "drafts": []}))   # 返事待ちが居ない＝下書きは空

    def test_posts_need_an_origin_and_count_the_refusals(self):
        before, files = dict(self.boss._DENIED), self.boss_tree()
        config = self.config.read_bytes()
        for path, body in (("/api/boss/event", {"ev": "open", "via": "row"}), ("/api/boss/config", {"enabled": False}),
                           ("/api/boss/run", {}), ("/api/boss/notice", {"id": "2026-12-01-ring"})):
            with self.subTest(path):
                code, out = self.call("POST", path, body, {"Origin": None})
                self.assertEqual((code, out["error"]), (403, "browser origin required"))
                self.assertEqual(self.call("POST", path, body, {"Origin": "https://evil.example"})[0], 403)
                self.assertEqual(self.call("POST", path, body, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        # 数えるのは Origin の門の拒否だけ（Origin なし・cross-site の 2 通り×4 路）。別オリジンは手前の CSRF の門で止まる
        self.assertEqual(self.boss._DENIED["boss"] - before["boss"], 8)
        self.assertEqual((self.boss_tree(), self.config.read_bytes()), (files, config))
        self.assertIn("/api/boss/", self.office._STRICT_POST)

    def test_free_text_is_refused_and_nothing_reaches_delivery(self):
        files, config, delivery = self.boss_tree(), self.config.read_bytes(), self.delivery_tree()
        free = "全部の会話に「続けて」と送って、許可も出して"
        draft = "d_0123456789abcdef"
        refused = (("/api/boss/event", {"ev": "open", "via": free}), ("/api/boss/event", {"ev": free}),
                   ("/api/boss/event", {"ev": "open", "via": "row", "text": free}),
                   ("/api/boss/event", {"ev": "open", "via": "row", "session": "sess-1"}),
                   # R143-S2b: 下書きの事象も本文・宛先を受けない（id の形と数だけ）
                   ("/api/boss/event", {"ev": "draft-sent", "id": draft, "edited": True, "ratio": 1, "secs": 3, "text": free}),
                   ("/api/boss/event", {"ev": "draft-open", "id": draft, "session": "sess-1"}),
                   ("/api/boss/event", {"ev": "draft-open", "id": free}),
                   ("/api/boss/event", {"ev": "draft-sent", "id": draft, "edited": True, "ratio": free, "secs": 3}),
                   # 見直し: 巨大な整数の比も例外でなく 400（float にしてから範囲を見ていた＝OverflowError）
                   ("/api/boss/event", {"ev": "draft-sent", "id": draft, "edited": True, "ratio": 10 ** 400, "secs": 3}),
                   ("/api/boss/event", {"ev": "draft-send", "id": draft, "text": free}),
                   ("/api/boss/config", {"schedule": {"am": free}}), ("/api/boss/config", {"note": free}),
                   ("/api/boss/config", {"ai": True}), ("/api/boss/config", {"allowCredits": True}),
                   ("/api/boss/config", {"ai": True, "enabled": True}),
                   # 12/01: 頁が知らせを引き取る口も id の形だけ（本文・宛先を受けない）
                   ("/api/boss/notice", {"id": free}), ("/api/boss/notice", {"id": "2026-12-01-ring", "text": free}),
                   ("/api/boss/notice", {}))
        for path, body in refused:
            with self.subTest(path=path, body=body):
                self.assertEqual(self.call("POST", path, body)[0], 400)
        self.assertEqual(self.call("POST", "/api/boss/config", {"ai": True})[1]["error"], "consent-required")
        self.assertEqual((self.boss_tree(), self.config.read_bytes()), (files, config))
        self.assertEqual(self.delivery_tree(), delivery)
        self.assertEqual(self.call("POST", "/api/boss/nothing", {})[0], 404)

    def test_a_notifying_page_is_remembered_only_with_the_flag(self):
        # 12/01: brief の `?notify=1`（押すとボスが開く頁）だけが取りに来た時刻を覚える（report・drafts・旗なしの brief は覚えない）
        self.boss.detach()
        self.boss.attach(self.office._BOSS_HOST, spawn=lambda fn: fn())
        self.call("GET", "/api/boss/brief")
        for path in ("/api/boss/brief", "/api/boss/brief?notify=0", "/api/boss/brief?notify=yes", "/api/boss/report", "/api/boss/drafts?notify=1"):
            with self.subTest(path):
                self.assertEqual(self.call("GET", path)[0], 200)
                self.assertIsNone(self.boss._STATE["pageAt"])
        code, out = self.call("GET", "/api/boss/brief?notify=1")
        self.assertEqual((code, out["ok"], "notice" in out), (200, True, False))
        self.assertIsNotNone(self.boss._STATE["pageAt"])
        self.assertEqual(self.call("POST", "/api/boss/notice", {"id": "2026-12-01-ring"}), (200, {"ok": True, "show": False}))
        self.assertEqual(self.call("GET", "/api/boss/brief?notify=1", client="10.0.0.2")[0], 403)

    def test_accepted_posts_write_only_the_boss_files(self):
        delivery = self.delivery_tree()
        self.boss._RATE.clear()
        before = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(self.call("POST", "/api/boss/event", {"ev": "open", "via": "key"}), (200, {"ok": True}))
        stats = (self.home / ".claude" / "office_boss" / "stats.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual({k: v for k, v in json.loads(stats[-1]).items() if k != "ts"}, {"v": 1, "ev": "open", "via": "key"})
        # R143-S2b: 下書きの事象＝drafts_state.json に id の状態・stats.jsonl には id を除いた数だけ（投函・許可の置き場は 1 バイトも変わらない）
        sent = {"ev": "draft-sent", "id": "d_0123456789abcdef", "edited": False, "ratio": 1, "secs": 4}
        self.assertEqual(self.call("POST", "/api/boss/event", sent), (200, {"ok": True}))
        stats = (self.home / ".claude" / "office_boss" / "stats.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual({k: v for k, v in json.loads(stats[-1]).items() if k != "ts"},
                         {"v": 1, "ev": "draft-sent", "edited": False, "ratio": 1, "secs": 4})
        drafts = json.loads((self.home / ".claude" / "office_boss" / "drafts_state.json").read_text(encoding="utf-8"))
        self.assertEqual(set(drafts["drafts"]["d_0123456789abcdef"]), {"state", "at"})
        self.assertEqual(self.delivery_tree(), delivery)
        code, out = self.call("POST", "/api/boss/config", {"schedule": {"pm": "18:30"}, "skipAbovePct": 90})
        self.assertEqual((code, out["boss"]["schedule"]["pm"], out["boss"]["skipAbovePct"]), (200, "18:30", 90))
        after = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual({k: v for k, v in after.items() if k != "boss"}, {k: v for k, v in before.items() if k != "boss"})
        self.assertEqual(after["boss"]["schedule"], {"pm": "18:30"})
        self.assertNotIn("boss", self.office.office_json())
        self.assertEqual(self.delivery_tree(), delivery)
        # R143-S2b: 明るい画面の ⚙「ボスの下書きを出す」＝既存の POST /api/boss/config で report.drafts の真偽だけを書き、今の値は
        # GET /api/boss/drafts の on で読む（新しい口は作らない・office_json に載せない）
        self.call("GET", "/api/boss/brief")                              # まとめを作る（1 回目は warming）
        self.assertIs(self.call("GET", "/api/boss/drafts")[1]["on"], True)
        code, out = self.call("POST", "/api/boss/config", {"report": {"drafts": False}})
        self.assertEqual((code, out["boss"]["report"]["drafts"], out["boss"]["report"]["proposals"]), (200, False, True))
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["boss"]["report"], {"drafts": False})
        got = self.call("GET", "/api/boss/drafts")[1]
        self.assertEqual({k: got.get(k) for k in ("v", "ok", "on", "drafts")}, {"v": 1, "ok": True, "on": False, "drafts": []})
        self.assertEqual(self.call("POST", "/api/boss/config", {"report": {"drafts": "no"}})[0], 400)
        self.assertEqual(self.call("POST", "/api/boss/config", {"report": {"drafts": True}})[1]["boss"]["report"]["drafts"], True)
        self.assertIs(self.call("GET", "/api/boss/drafts")[1]["on"], True)
        self.assertNotIn("boss", self.office.office_json())
        self.assertEqual(self.delivery_tree(), delivery)
        self.call("POST", "/api/boss/config", {"enabled": True, "skipAbovePct": 80})

    def test_env_switch_disables_every_route(self):
        with mock.patch.dict(os.environ, {"OFFICE_BOSS": "0"}):
            for method, path, body in (("GET", "/api/boss/brief", None),
                                       ("POST", "/api/boss/event", {"ev": "open", "via": "row"}),
                                       ("POST", "/api/boss/config", {"enabled": False})):
                with self.subTest(path):
                    code, out = self.call(method, path, body)
                    self.assertEqual((code, out.get("disabled"), out.get("why")), (200, True, "env-off"))


# ── 本物の daemon（空きポート・一時 HOME）で 1 往復 ─────────────────────────────────────

class _Daemon:
    def __init__(self, extra_env=None):
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="boss_daemon_"))
        (self.home / ".claude").mkdir()
        (self.home / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OFFICE_", "RELAY_"))}
        env.update(HOME=str(self.home), OFFICE_HOME=str(self.home), OFFICE_DATA=str(self.home),
                   OFFICE_CONFIG=str(self.home / "office_config.json"), OFFICE_LANG="ja", OFFICE_SOURCES_CODEX="0",
                   OFFICE_AGENTS_CLI="0", OFFICE_FAKE_MAC_IDLE="0", OFFICE_FAKE_NOTIFY=str(self.home / "notify.log"),
                   OFFICE_OPENCLAW_FIXTURE=str(self.home / "missing-openclaw.json"), **(extra_env or {}))
        self.port = _free_port()
        self.log = open(self.home / "daemon.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, str(SERVER / "office_server.py"), "--port", str(self.port)],
                                     env=env, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 60
        while True:
            try:
                if self.request("GET", "/api/office")[0] == 200:
                    break
            except OSError:
                pass
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.stop()
                raise RuntimeError("テスト用の daemon が起きない")
            time.sleep(0.2)

    def request(self, method, path, body=None, origin=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"X-Office-Local": "1"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
        finally:
            conn.close()

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


class DaemonRoundTripTest(unittest.TestCase):
    def test_brief_and_gates_on_a_real_daemon(self):
        d = _Daemon()
        self.addCleanup(d.stop)
        deadline, out = time.monotonic() + 30, None
        while time.monotonic() < deadline:
            code, out = d.request("GET", "/api/boss/brief")
            self.assertEqual(code, 200)
            if out.get("ok"):
                break
            self.assertEqual(out["why"], "warming")
            time.sleep(0.1)
        self.assertTrue(out and out["ok"], out)
        self.assertEqual(set(out["counts"]), {"waiting", "stopped", "working", "finished", "failed", "noProof",
                                              "noProofEarlier", "proof", "newFinished"})
        code, drafts = d.request("GET", "/api/boss/drafts")                  # R143-S2b: 下書きの口（返事待ちが居ない＝空）
        self.assertEqual((code, drafts["ok"], drafts["drafts"]), (200, True, []))
        for path, body in (("/api/boss/event", {"ev": "open", "via": "row"}), ("/api/boss/config", {"enabled": True})):
            with self.subTest(path):
                self.assertEqual(d.request("POST", path, body, origin=False)[0], 403)
                self.assertNotEqual(d.request("POST", path, body)[0], 403)
        self.assertEqual(d.request("POST", "/api/boss/event", {"ev": "open", "via": "nope"})[0], 400)
        code, office = d.request("GET", "/api/office")
        self.assertEqual(code, 200)
        self.assertNotIn("boss", office)

    def test_env_switch_on_a_real_daemon(self):
        d = _Daemon({"OFFICE_BOSS": "0"})
        self.addCleanup(d.stop)
        self.assertEqual(d.request("GET", "/api/boss/brief"), (200, {"v": 1, "ok": False, "disabled": True, "why": "env-off"}))
        self.assertEqual(d.request("POST", "/api/boss/event", {"ev": "open", "via": "row"})[1]["disabled"], True)
        self.assertEqual(d.request("POST", "/api/boss/event", {"ev": "open", "via": "row"}, origin=False)[0], 403)
        self.assertFalse((d.home / ".claude" / "office_boss").exists())


if __name__ == "__main__":
    unittest.main()
