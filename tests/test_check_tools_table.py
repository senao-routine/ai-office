# -*- coding: utf-8 -*-
"""R144-M3-S2a 表の検査（tools/check_tools_table.py・正本の 4 節 #16）: 内側の約束が崩れた表は赤・知らない欄では落ちない・
外側（Codex の自己申告・Claude の --help・本人の models.json）の食い違いは赤・材料が無ければ ⚠ だけ。一時のフォルダだけを使う。"""
import copy
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("check_tools_table", ROOT / "tools" / "check_tools_table.py")
ctt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ctt)
ROWS = json.loads((ROOT / "ui" / "core" / "tools.json").read_text(encoding="utf-8"))
HELP = {"efforts": ["low", "medium", "high", "xhigh", "max"],
        "permission_modes": ["acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"]}


def tool(rows, tid):
    return next(r for r in rows if r["id"] == tid)


def _codex0(rows):
    return tool(rows, "codex")["models"][0]


# 内側の約束が崩れた表（開発時の検査は赤・実行時の読みは「有効な表が無い」＝指定なしの起動だけ・同じ基準の 1 本）
BROKEN = {
    "根が配列でない": lambda rows: rows.clear() or rows.append("x"),
    "モデルの id が重なる": lambda rows: tool(rows, "codex")["models"].append(copy.deepcopy(_codex0(rows))),
    "道具の列に無い effort": lambda rows: _codex0(rows)["efforts"].append("turbo"),
    "effort が重なる": lambda rows: tool(rows, "claude")["efforts"].append("low"),
    "「-」で始まる値": lambda rows: _codex0(rows).update(id="--help"),
    "名前だけの道具に models": lambda rows: tool(rows, "bot")["models"].append({"id": "x", "efforts": ["low"]}),
    "1M の行の元が無い": lambda rows: tool(rows, "claude")["models"].append({"id": "no-such[1m]", "efforts": ["low"]}),
    "一覧に飛ばす値": lambda rows: tool(rows, "claude")["permissionModes"].append("bypassPermissions"),
    "一覧が無い": lambda rows: tool(rows, "claude").pop("permissionModes"),
    "Claude 以外に一覧": lambda rows: tool(rows, "codex").update(permissionModes=["plan"]),
    "Codex の行が無い": lambda rows: rows.remove(tool(rows, "codex")),
    "モデルの effort が空": lambda rows: _codex0(rows).update(efforts=[]),
    "道具の id とモデルの id が重なる": lambda rows: _codex0(rows).update(id="claude"),
}


def broken(fn):
    rows = copy.deepcopy(ROWS)
    fn(rows)
    return rows


class InnerTest(unittest.TestCase):
    def test_the_table_passes(self):
        self.assertEqual(ctt.inner(ROWS), [])

    def test_unknown_fields_do_not_fail(self):
        rows = copy.deepcopy(ROWS)
        for row in rows:
            row["roles"] = {"light": {"model": "x", "effort": "low"}}
            row["minCli"] = "0.0.1"
        self.assertEqual(ctt.inner(rows), [])

    def test_broken_tables_are_red(self):
        for why, fn in BROKEN.items():
            with self.subTest(why=why):
                self.assertNotEqual(ctt.inner(broken(fn)), [], why)


class OneStandardTest(unittest.TestCase):
    """【3】実行時の読み（server/office_tools.parse_table）と開発時の検査（inner）は、必須の欄と行の整合の基準が 1 本
    （office_tools.table_errors）。開発時に赤の表は、実行時も「有効な表が無い」＝指定なしの起動だけ。知らない欄では落ちない。"""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("office_tools_one", ROOT / "server" / "office_tools.py")
        cls.t = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.t)

    def test_broken_tables_are_refused_at_runtime_too(self):
        for why, fn in BROKEN.items():
            with self.subTest(why=why):
                rows = broken(fn)
                self.assertNotEqual(ctt.inner(rows), [], why)
                self.assertEqual(self.t.parse_table(rows), {}, f"開発時に赤の表を、実行時は有効な表として読んだ: {why}")
        rows = copy.deepcopy(ROWS)
        for row in rows:
            row["roles"] = {"light": {"model": "x", "effort": "low"}}
            row["minCli"] = "0.0.1"
        self.assertEqual(set(self.t.parse_table(rows)), {r["id"] for r in ROWS}, "知らない欄で実行時の読みが落ちた")

    def test_missing_permission_modes_allows_only_unspecified(self):
        tmp = ROOT / "tests" / "artifacts" / ".tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="tools-one-", dir=tmp) as d:
            path = pathlib.Path(d) / "tools.json"
            path.write_text(json.dumps(broken(BROKEN["一覧が無い"])), encoding="utf-8")
            with mock.patch.object(self.t, "CATALOG", path):
                model = tool(ROWS, "claude")["models"][0]["id"]
                self.assertEqual(self.t.check("claude", model, "")[0], None, "一覧の無い表でモデルの指定を通した")
                self.assertEqual(self.t.check("claude", "", "low")[1], None, "一覧の無い表で effort の指定を通した")
                self.assertEqual(self.t.check("codex", tool(ROWS, "codex")["models"][0]["id"], "")[0], None)
                self.assertEqual(self.t.check("claude", "", ""), ("", ""), "一覧の無い表で指定なしまで断った")

    def test_the_dev_check_is_the_runtime_function(self):
        with mock.patch.object(ctt.office_tools, "table_errors", return_value=["ここだけの印"]):
            self.assertEqual(ctt.inner(ROWS), ["ここだけの印"], "開発時の検査が実行時の基準（table_errors）を呼んでいない")


class OuterTest(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / "tests" / "artifacts" / ".tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="tools-table-", dir=tmp)
        self.home = pathlib.Path(self._tmp.name)
        (self.home / ".codex").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def cache(self, models):
        (self.home / ".codex" / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": slug, "supported_reasoning_levels": [{"effort": e} for e in efforts]} for slug, efforts in models.items()]}),
            encoding="utf-8")

    def test_codex_self_report(self):
        self.assertEqual(ctt.outer_codex(ROWS, self.home)[0], [])               # 材料が無い＝⚠ だけ
        self.assertTrue(ctt.outer_codex(ROWS, self.home)[1])
        good = {m["id"]: m["efforts"] for m in tool(ROWS, "codex")["models"]}
        self.cache(good)
        self.assertEqual(ctt.outer_codex(ROWS, self.home), ([], []))
        lightest = tool(ROWS, "codex")["models"][-1]["id"]
        self.cache({**good, tool(ROWS, "codex")["models"][0]["id"]: ["low"]})
        self.assertTrue(ctt.outer_codex(ROWS, self.home)[0], "自己申告に無い effort を見逃した")
        self.cache({k: v for k, v in good.items() if k != lightest})
        errs, warns = ctt.outer_codex(ROWS, self.home)
        self.assertEqual((errs, len(warns)), ([], 1), "自己申告に無いモデルは ⚠")

    def test_claude_help(self):
        self.assertEqual(ctt.outer_claude(ROWS, HELP), ([], []))
        self.assertTrue(ctt.outer_claude(ROWS, None)[1])
        no_manual = {**HELP, "permission_modes": [m for m in HELP["permission_modes"] if m != "manual"]}
        self.assertTrue(ctt.outer_claude(ROWS, no_manual)[0], "--help に無い --permission-mode の値を見逃した")
        rows = copy.deepcopy(ROWS)
        tool(rows, "claude")["efforts"].append("ultra")
        tool(rows, "claude")["models"][0]["efforts"].append("ultra")
        self.assertTrue(ctt.outer_claude(rows, HELP)[0], "--help に無い effort を見逃した")

    def test_models_json(self):
        path = self.home / "models.json"
        ids = {tid: {f"k{i}": m["id"] for i, m in enumerate(tool(ROWS, tid)["models"])} for tid in ("claude", "codex")}
        path.write_text(json.dumps({"ids": ids, "retired": {"old-model-id": "x"}}), encoding="utf-8")
        self.assertEqual(ctt.outer_models_json(ROWS, str(path)), ([], []))
        self.assertTrue(ctt.outer_models_json(ROWS, "")[1], "MODELS_JSON が無いのに ⚠ を出さない")
        path.write_text(json.dumps({"ids": {**ids, "codex": {"k0": "new-model-id"}}, "retired": {}}), encoding="utf-8")
        self.assertTrue(ctt.outer_models_json(ROWS, str(path))[0], "ids と表の食い違いを見逃した")
        retired = {tool(ROWS, "codex")["models"][0]["id"]: "x"}
        path.write_text(json.dumps({"ids": ids, "retired": retired}), encoding="utf-8")
        self.assertTrue(ctt.outer_models_json(ROWS, str(path))[0], "退役した id が表に残るのを見逃した")


class HelpRunTest(unittest.TestCase):
    """【10】「CLI を回せない」（無い・起こせない・0 以外で終わる＝⚠・終了 0）と「help が表を裏づけない」（0 で終わったのに列挙が無い・
    表の値が無い＝赤・終了 1）を分ける。片方の列挙だけ取れたときは、取れた方を照合する。偽の claude（help を印字するだけ）で回す。"""
    EFFORT = "  --effort <level>   Effort level for the session (low, medium, high, xhigh, max)\n"
    MODES = ('  --permission-mode <mode>   Permission mode (choices: "acceptEdits", "auto", "bypassPermissions", '
             '"manual", "dontAsk", "plan")\n')

    def setUp(self):
        tmp = ROOT / "tests" / "artifacts" / ".tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="tools-help-", dir=tmp)
        self.root = pathlib.Path(self._tmp.name)
        (self.root / "home").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def fake(self, text, rc=0):
        (self.root / "help.txt").write_text("Usage: claude [options]\n\nOptions:\n" + text + "\n", encoding="utf-8")
        exe = self.root / "claude"
        exe.write_text(f'#!/bin/sh\ncat "{self.root / "help.txt"}"\nexit {rc}\n', encoding="utf-8")
        exe.chmod(0o755)
        return str(exe)

    def run_main(self, bin_path):
        env = {k: v for k, v in os.environ.items() if k != "MODELS_JSON"}
        env["OFFICE_CLAUDE_BIN"] = bin_path
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out):
            rc = ctt.main(["--home", str(self.root / "home")])
        return rc, out.getvalue()

    def test_good_help_passes(self):
        rc, out = self.run_main(self.fake(self.EFFORT + self.MODES))
        self.assertEqual(rc, 0, out)
        self.assertNotIn("--help", "".join(line for line in out.splitlines() if line.startswith("⚠")), out)

    def test_help_without_the_lists_is_red(self):
        rc, out = self.run_main(self.fake("  --model <model>   Model for the session\n"))
        self.assertEqual(rc, 1, f"help が 0 で終わったのに列挙が無いのを ⚠ で済ませた: {out}")
        self.assertIn("--effort の列挙が無い", out)
        self.assertIn("--permission-mode の列挙が無い", out)

    def test_one_list_is_checked_and_the_other_is_red(self):
        no_manual = self.MODES.replace('"manual", ', "")
        rc, out = self.run_main(self.fake(no_manual))
        self.assertEqual(rc, 1, out)
        self.assertIn("--help の --permission-mode に無い manual", out, "取れた方（--permission-mode）を照合していない")
        self.assertIn("--effort の列挙が無い", out)
        rc, out = self.run_main(self.fake(self.EFFORT.replace(", max", "")))
        self.assertEqual(rc, 1, out)
        self.assertIn("--help の --effort に無い max", out, "取れた方（--effort）を照合していない")
        self.assertIn("--permission-mode の列挙が無い", out)

    def test_cli_that_cannot_run_is_only_a_warning(self):
        for bin_path in (self.fake(self.EFFORT + self.MODES, rc=3), str(self.root / "no-such-claude")):
            with self.subTest(bin=bin_path):
                rc, out = self.run_main(bin_path)
                self.assertEqual(rc, 0, out)
                self.assertIn("CLI を回せない", out)


if __name__ == "__main__":
    unittest.main()
