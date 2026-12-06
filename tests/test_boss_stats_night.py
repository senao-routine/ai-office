# -*- coding: utf-8 -*-
"""tools/boss_stats.py --night-replay（夜の名簿の再現＝R143 の S2a の前の関所）の検査。

ボスの tick が ~/.claude/office_boss/stats.jsonl に書く replay の行を晩ごとに足し、直近 3 晩で 再現／対象 が 90% 以上かを
終了コードで答える（0＝進む／1＝止まる／2＝データ不足）。読むだけ・出すのは数と日付だけ（会話の印を出さない）。
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("boss_stats_night_t", ROOT / "tools" / "boss_stats.py")
stats = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stats)

NOW = datetime(2026, 11, 25, 6, 0).timestamp()
MARK = "a1b2c3d4"                     # 夜の控えの会話の印（出力に出てはいけない）


def at(day, hour):
    return int(datetime(2026, 11, day, hour, 5).timestamp())


def replay(day, hour, eligible, reproduced, ok=True, why="", **more):
    row = {"v": 1, "ts": at(day, hour) + 3600 * 8, "ev": "replay", "slot": "n22" if hour >= 12 else "n02",
           "at": at(day, hour), "ok": ok, "why": why, "n": eligible + 1, "eligible": eligible, "reproduced": reproduced,
           "changed": 1, "notHuman": 0, "unknown": 0}
    row.update(more)
    return row


class NightReplayGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="boss_stats_night_")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.folder = self.home / ".claude" / "office_boss"
        self.folder.mkdir(parents=True)

    def write(self, rows):
        (self.folder / "stats.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def run_gate(self):
        return stats.night_replay(str(self.home), NOW)

    def test_no_file_or_too_few_nights_is_short(self):
        report, code = self.run_gate()
        self.assertEqual((code, report["nights"], report["ratio"]), (2, [], None))
        self.write([replay(23, 22, 5, 5), replay(24, 22, 4, 4)])
        report, code = self.run_gate()
        self.assertEqual((code, len(report["nights"])), (2, 2), "2 晩で進む／止まるを答えた")

    def test_three_nights_at_ninety_percent_go_and_below_stop(self):
        # 22 時の控えと翌 2 時の控えは同じ晩（21 日の晩＝21 日 22 時＋22 日 2 時）
        rows = [replay(21, 22, 5, 5), replay(22, 2, 5, 4), replay(22, 22, 6, 6), replay(23, 22, 4, 3)]   # 18／20＝90%
        self.write(rows)
        report, code = self.run_gate()
        self.assertEqual(code, 0, report)
        self.assertEqual([n["night"] for n in report["nights"]], ["2026-11-23", "2026-11-22", "2026-11-21"])
        self.assertEqual((report["nights"][2]["eligible"], report["nights"][2]["reproduced"], report["nights"][2]["rows"]), (10, 9, 2))
        self.assertEqual((report["eligible"], report["reproduced"], report["ratio"]), (20, 18, 0.9))
        self.write(rows + [replay(24, 22, 10, 7)])       # 新しい 3 晩（22・23・24 日）＝16／20＝80%
        report, code = self.run_gate()
        self.assertEqual((code, report["ratio"], report["result"]), (1, 0.8, "止まる"))

    def test_only_ok_rows_with_targets_count_as_nights(self):
        self.write([
            replay(20, 22, 5, 5), replay(21, 22, 5, 5),
            replay(22, 22, 0, 0),                                  # 対象 0 の晩＝見た晩に数えない
            replay(23, 22, 9, 0, ok=False, why="db-busy"),         # 数えられなかった回＝足さない・理由だけ数える
            {"v": 1, "ts": at(23, 22), "ev": "night", "slot": "n22", "n": 1, "ids": [MARK]},
            replay(24, 22, 5, 5, at=NOW + 60),                     # 今より先の時刻＝読まない
            "壊れた行", {"ev": "replay", "at": True, "ok": True, "eligible": 9, "reproduced": 9},
        ])
        report, code = self.run_gate()
        self.assertEqual((code, len(report["nights"]), report["emptyNights"], report["failed"], report["snapshots"]),
                         (2, 2, 1, {"db-busy": 1}, 1))
        self.assertNotIn(MARK, json.dumps(report), "夜の控えの会話の印を出した")

    def test_links_and_fifos_are_not_read(self):
        real = self.home / "elsewhere.jsonl"
        real.write_text(json.dumps(replay(21, 22, 5, 5)) + "\n", encoding="utf-8")
        os.symlink(real, self.folder / "stats.jsonl")
        report, code = self.run_gate()
        self.assertEqual((code, report["result"]), (2, "データ不足（控えのファイルが読めない）"))

    def test_cli_answers_with_the_exit_code_and_writes_nothing(self):
        self.write([replay(21, 22, 5, 5), replay(22, 22, 5, 5), replay(23, 22, 5, 5),
                    {"v": 1, "ts": at(23, 22), "ev": "night", "slot": "n22", "n": 1, "ids": [MARK]}])
        before = sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in self.folder.iterdir())
        env = dict(os.environ, OFFICE_HOME=str(self.home), HOME=str(self.home))
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "boss_stats.py"), "--night-replay", "--now", str(NOW)],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("進む", done.stdout)
        self.assertNotIn(MARK, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout.splitlines()[-1])["ratio"], 1.0)
        self.assertEqual(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in self.folder.iterdir()), before,
                         "数えの道具がボスのフォルダに書いた")


if __name__ == "__main__":
    unittest.main()
