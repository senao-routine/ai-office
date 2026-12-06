# -*- coding: utf-8 -*-
"""識別の掟の静的検査（R144-M3-S1c・計画の 1 節「識別の掟の静的検査」①③・3.2 の R2-1／R2-4・正本の 4 節 #24 ⑤）。

① 持ち主の決定（端末と会話の結び・判定）に時刻・cwd・名前を使わない（I1）＝その関数の中で時刻・cwd・名前の属性に触れない・
   時刻の口（time・datetime）を呼ばない。結びの時刻の印（identityAgeSec の元）を押すのは term_link_once の 1 か所だけ（決め手には使わない）。
③ 結び（表示）の経路は端末へ書く口を呼ばない（I5＝アプリのコードは端末へキー列を作って書かない）。
R2-4 結びを書き換えるのは正の観測だけ＝Term.session へ代入するのは __init__ と relink だけ・relink は sid の無い回に何も書かない。
シグナルを送る場所（②）は tests/test_signal_sites.py。
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
# 持ち主の決定に使ってはいけない属性（時刻・cwd・名前・更新時刻）。Proc.name（プロセスの種類）は where_label の外の決め手には使わない
TIME_CWD_NAME = frozenset(("cwd", "startedAt", "started_at", "startedat", "lstart", "name", "mtime", "st_mtime", "at",
                           "last_viewed", "ended_at", "waitingFor", "monotonic", "time"))
TIME_MODULES = frozenset(("time", "datetime"))
# 端末へ書く口（打鍵・大きさ・入力）
WRITE_CALLS = frozenset(("write", "resize", "write_input", "send_keys", "paste_buffer", "_term_post", "termInput"))


def functions(path, names):
    """path の中の関数（クラスの中も）の名前 → ast.FunctionDef。名前が無ければ赤にするため、見つかった物だけ返す。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and f"{node.name}.{item.name}" in names:
                    out[f"{node.name}.{item.name}"] = item
        elif isinstance(node, ast.FunctionDef) and node.name in names:
            out.setdefault(node.name, node)
    return out


def attrs_of(fn):
    return {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}


def calls_of(fn):
    names = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            names.add(f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else "")
    return names


def module_names(fn):
    """関数の中で使う「モジュール.属性」の頭（time.monotonic の time など）。"""
    return {n.value.id for n in ast.walk(fn) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}


# 持ち主の決定をする関数（時刻・cwd・名前に触れない）。R144-M3-S2b-1: 判定の全部（hosted・行 0 本の証人・Codex の印）と判定の控え
DECIDERS = {
    SERVER / "session_identity.py": ("_live_ok", "_term_row", "link_row_for_term", "link_for_term", "verdict",
                                     "_verdict_claude", "_hosted", "_no_rows", "_thread_of", "_verdict_codex"),
    SERVER / "office_pty.py": ("Term.relink", "Term.link_missed", "Term.owned_pids", "Term.link_view", "link_views",
                               "owned_pids", "relink", "term_views", "stopping_sessions"),
}
# 結び（表示）と判定（場所の札）の経路（端末へ書かない）
LINK_PATH = {
    SERVER / "session_identity.py": ("_live_ok", "_term_row", "link_row_for_term", "link_for_term", "verdict",
                                     "_verdict_claude", "_hosted", "_no_rows", "_thread_of", "_verdict_codex"),
    SERVER / "office_pty.py": ("Term.relink", "Term.link_missed", "Term.owned_pids", "Term.link_view", "Term._link_locked",
                               "Term.link_public", "Term.public", "link_views", "owned_pids", "relink", "term_views",
                               "stopping_sessions"),
    SERVER / "office_server.py": ("term_link_once", "_term_link_loop", "start_term_link", "stop_term_link",
                                  "term_verdict", "term_verdict_query", "_verdict_views"),
}


class IdentityRulesTest(unittest.TestCase):
    def test_owner_decisions_use_no_time_cwd_or_name(self):
        """① I1: 端末と会話の結び・判定の関数は、時刻・cwd・名前の属性に触れず、時刻の口を呼ばない（R2-1 の根＝時刻の近さで結んだ）。"""
        for path, names in DECIDERS.items():
            found = functions(path, set(names))
            self.assertEqual(set(found), set(names), f"{path.name}: 検査する関数が見つからない（名前を変えたら表も直す）")
            for name, fn in found.items():
                with self.subTest(fn=f"{path.name}:{name}"):
                    self.assertFalse(attrs_of(fn) & TIME_CWD_NAME, f"時刻・cwd・名前に触れた: {sorted(attrs_of(fn) & TIME_CWD_NAME)}")
                    self.assertFalse(module_names(fn) & TIME_MODULES, "時刻の口を呼んだ")

    def test_term_link_once_uses_time_only_for_the_stamp(self):
        """結びの時刻の印は term_link_once が 1 回だけ押す（time.monotonic）＝決め手には使わない（行の時刻・cwd・名前に触れない）。"""
        fn = functions(SERVER / "office_server.py", {"term_link_once"})["term_link_once"]
        self.assertFalse(attrs_of(fn) & (TIME_CWD_NAME - {"monotonic", "time"}))
        stamps = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "time.monotonic"]
        self.assertEqual(len(stamps), 1)

    def test_term_verdict_uses_time_only_for_freshness(self):
        """R144-M3-S2b-1: 判定の口（term_verdict）が時刻を使うのは、照会の鮮度（newer_than＝要求の時刻）・一覧に載らない候補の若さ（now）・
        答えの古さだけ＝行・端末の時刻・cwd・名前には触れない（持ち主は時刻で決めない＝I1）。"""
        fn = functions(SERVER / "office_server.py", {"term_verdict"})["term_verdict"]
        self.assertFalse(attrs_of(fn) & (TIME_CWD_NAME - {"monotonic", "time"}), sorted(attrs_of(fn) & TIME_CWD_NAME))
        stamps = sorted(ast.unparse(n.func) for n in ast.walk(fn) if isinstance(n, ast.Call)
                        and ast.unparse(n.func) in ("time.monotonic", "time.time"))
        self.assertEqual(stamps, ["time.monotonic", "time.time", "time.time"], "時刻の口を足した（使い道を決めた 3 つから増やさない）")

    def test_link_path_never_writes_to_a_terminal(self):
        """③ I5: 結びの経路は端末へ書く口（打鍵・大きさ・入力）を呼ばない。"""
        for path, names in LINK_PATH.items():
            found = functions(path, set(names))
            self.assertEqual(set(found), set(names), f"{path.name}: 検査する関数が見つからない")
            for name, fn in found.items():
                with self.subTest(fn=f"{path.name}:{name}"):
                    self.assertFalse(calls_of(fn) & WRITE_CALLS, f"端末へ書く口を呼んだ: {sorted(calls_of(fn) & WRITE_CALLS)}")

    def test_session_is_written_only_by_relink(self):
        """R2-4: Term.session へ代入するのは __init__ と relink だけ（失敗・行なしでは書かない＝None から組み直さない）。"""
        tree = ast.parse((SERVER / "office_pty.py").read_text(encoding="utf-8"))
        writers = []
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            for fn in [n for n in cls.body if isinstance(n, ast.FunctionDef)]:
                for node in ast.walk(fn):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target] \
                        if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
                    for t in targets:
                        if isinstance(t, ast.Attribute) and t.attr == "session":
                            writers.append(f"{cls.name}.{fn.name}")
        self.assertEqual(sorted(writers), ["Term.__init__", "Term.relink"])
        text = (SERVER / "office_pty.py").read_text(encoding="utf-8")
        relink = functions(SERVER / "office_pty.py", {"Term.relink"})["Term.relink"]
        src = ast.get_source_segment(text, relink)
        guard, write = src.index("if not self._linked or not isinstance(sid, str) or not sid:"), src.index("self.session = sid")
        self.assertLess(guard, write, "sid の無い回に書かない守りが、書く前に無い")

    def test_the_checker_sees_time_and_writes(self):
        """検査器が空振りしない（写しの字に時刻・cwd・書く口を足すと拾う）。"""
        fn = ast.parse("def f(r, t):\n    if r.startedAt - time.time() < 5 and r.cwd:\n        t.write(b'x')\n").body[0]
        self.assertEqual(attrs_of(fn) & TIME_CWD_NAME, {"startedAt", "cwd", "time"})
        self.assertEqual(module_names(fn) & TIME_MODULES, {"time"})
        self.assertEqual(calls_of(fn) & WRITE_CALLS, {"write"})


if __name__ == "__main__":
    unittest.main()
