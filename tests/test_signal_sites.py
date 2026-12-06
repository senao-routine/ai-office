# -*- coding: utf-8 -*-
"""シグナルを送る場所の許可リスト（R144-M3-S1c・識別の掟 I4・正本の 4 節 #24 ②・計画 3.1.4）。

server/*.py の中で、プロセスへシグナルを送る呼び出し（os.kill・os.killpg・signal.pthread_kill・<子>.terminate()・
<子>.kill()・<子>.send_signal()）を AST で全部拾い、(ファイル, 関数, 呼び名) の数を許可リストと等号で比べる。
送ってよい相手は自分が起こした子（Popen）とその群・自分の端末に繋がる pid だけ＝外のプロセスへは送らない。
os.kill(pid, 0) は存在の確かめだけ（シグナルを送らない＝第 2 引数が 0 の字のときだけ許す）。
新しい場所を足す変更は、ここに行を足して理由を書く（足すのは設計の回で決めた物だけ）。
R143-S3a（ボスの実行器が自分の記録した子を再起動の後に始末する）が着地したら、その 1 行をここへ足す（正本の 4 節 #24 ② の唯一の例外）。
"""
import ast
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
SIGNAL_CALLS = frozenset(("kill", "killpg", "terminate", "send_signal", "pthread_kill"))

# (ファイル, 関数〔クラス.関数〕, 呼び名) → 数。理由は右の注釈（どれも自分が起こした子・その群・自分の端末に繋がる pid）
ALLOWED = Counter({
    ("office_actions.py", "_run_watcher", "os.killpg"): 2,     # 遠隔実行のレシピ＝自分が Popen した子の群（時間切れ・止める）
    ("office_actions.py", "kill_running", "os.killpg"): 1,     # 同じ子の群を本人の操作で止める
    ("office_proc.py", "_stop_group", "os.killpg"): 1,         # run_capture の子の群（時間切れ・出力の上限）
    ("office_proc.py", "_stop_group", "proc.kill"): 1,         # 同じ子（群が引けないとき）
    ("office_pty.py", "Term._kill_group", "os.killpg"): 2,     # 端末の子の群（SIGHUP→SIGKILL）
    ("office_pty.py", "Term._kill_group", "os.kill"): 1,       # 端末に繋がる pid（master を握っている間に控えた物＝掟 8）
    ("office_server.py", "session_listening", "os.kill"): 1,   # pid の存在の確かめだけ（シグナル 0）
    ("office_server.py", "_run_child", "os.killpg"): 1,        # 自分が起こした子の群（時間切れ）
})
EXISTENCE_ONLY = {("office_server.py", "session_listening", "os.kill")}   # 第 2 引数が 0 の字だけ


def _call_name(func):
    if isinstance(func, ast.Attribute):
        return func.attr, ast.unparse(func.value) + "." + func.attr
    if isinstance(func, ast.Name):
        return func.id, func.id
    return None, None


def signal_sites(text, filename):
    """ソース → [(ファイル, 関数, 呼び名, Call)]。関数の入れ子は「クラス.関数」・モジュールの直下は <module>。"""
    tree = ast.parse(text)
    found = []

    def visit(node, stack):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, stack + [child.name])
                continue
            if isinstance(child, ast.Call):
                short, full = _call_name(child.func)
                if short in SIGNAL_CALLS:
                    found.append((filename, ".".join(stack) or "<module>", full, child))
            visit(child, stack)

    visit(tree, [])
    return found


def aliased_imports(text):
    """シグナルの関数を名前で取り込む・getattr で引く形（字面の検査をすり抜ける口）。"""
    tree = ast.parse(text)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("os", "signal"):
            bad += [a.name for a in node.names if a.name in SIGNAL_CALLS or a.name == "*"]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
            for arg in node.args[1:2]:
                if isinstance(arg, ast.Constant) and arg.value in SIGNAL_CALLS:
                    bad.append("getattr:" + arg.value)
    return bad


class SignalSitesTest(unittest.TestCase):
    def test_signal_sites_match_the_allow_list(self):
        sites = []
        for path in sorted(SERVER.glob("*.py")):
            sites += signal_sites(path.read_text(encoding="utf-8"), path.name)
        got = Counter((f, fn, call) for f, fn, call, _node in sites)
        self.assertEqual(got, ALLOWED, "シグナルを送る場所が許可リストと違う（足すなら設計の回で決めて、この表に理由つきで足す）")
        for f, fn, call, node in sites:
            if (f, fn, call) in EXISTENCE_ONLY:
                with self.subTest(site=(f, fn, call)):
                    self.assertEqual(len(node.args), 2)
                    self.assertTrue(isinstance(node.args[1], ast.Constant) and node.args[1].value == 0,
                                    "存在の確かめの os.kill がシグナル 0 でない")

    def test_no_aliased_signal_functions(self):
        for path in sorted(SERVER.glob("*.py")):
            with self.subTest(file=path.name):
                self.assertEqual(aliased_imports(path.read_text(encoding="utf-8")), [])

    def test_the_checker_catches_new_sites(self):
        """検査器が空振りしない: 写しの字に足した送り口を数える（関数の中・クラスの中・存在の確かめでない os.kill・別名）。"""
        sample = ("import os, signal\n"
                  "def stop_other(pid):\n    os.kill(pid, signal.SIGTERM)\n"
                  "class X:\n    def end(self, p):\n        p.terminate()\n        p.send_signal(9)\n"
                  "def listen(pid):\n    os.kill(pid, 9)\n")
        got = Counter((fn, call) for _f, fn, call, _n in signal_sites(sample, "x.py"))
        self.assertEqual(got, Counter({("stop_other", "os.kill"): 1, ("X.end", "p.terminate"): 1,
                                       ("X.end", "p.send_signal"): 1, ("listen", "os.kill"): 1}))
        self.assertEqual(aliased_imports("from os import kill\nfrom signal import pthread_kill\ngetattr(os, 'killpg')\n"),
                         ["kill", "pthread_kill", "getattr:killpg"])


if __name__ == "__main__":
    unittest.main()
