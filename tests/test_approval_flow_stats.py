# -*- coding: utf-8 -*-
"""R116-S0: 許可の流れの観測（tools/approval_flow_stats.py）の番人。合成の監査 3 本（一時 HOME＝tests/artifacts/.tmp）で:

  ① 段（remote／review／mac／unjudged）×結果（allow-tap／allow-faceid／deny／expired／mac-answered）×入口の件数
  ② 掲示→決定の秒の中央値と p90（最近順位法）・決定の記録が無いもの（ターミナル・窓切れ）は秒を出さない
  ③ 窓（--days・今日を含む）の外は数えない・壊れた行／dict でない行で落ちない・5MB で回った `.1` も読む
  ④ 出力に本文・コマンド・パス・セッション id・askId・端末 id が 1 つも出ない（表と JSON の両方・CLI を本当に起動）
  ⑤ 読むだけ（監査のファイルを 1 バイトも変えない）
R142-S1-0 ②（計器）:
  ⑥ Mac の画面の入口（decide の行の via＝app-key／app-click／app-armed・表外は local）と、危ない種類の理由の度数
     （approval_policy.REASONS の記号だけ・表に無い記号は other）
  ⑦ POST /api/funnel は許可表の事象名と所要の ms だけを受け、ファイル（~/.claude/office_funnel.jsonl・0600・世代は 1 本）には度数の枠だけを書く・
     GET /api/office が掲示を最初に画面へ返した時に ask_seen を askId ごとに 1 回だけ（書けなくても書き直さない・id とセッションは書かない）・
     常駐は足すだけ（4 MiB で落とす・行の一部だけの書き込みは失敗）・14 日より古い行の掃除は常駐の起動時に 1 回だけ（別のファイルを置き換えない）
  ⑧ tools/funnel_report.py は終了コードで答える（0＝進む・1＝止まる・2＝データ不足〔上限に達した計器も〕・3＝在るのに読めない）・
     4 つの分母を混ぜない・読むだけ・本文を出さない
本番の ~/.claude には触らない（--home と --now を必ず渡す）。
"""
import contextlib
import datetime
import http.client
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "approval_flow_stats.py"
sys.path.insert(0, str(ROOT / "tools"))
import approval_flow_stats as afs  # noqa: E402

NOW = float(int(datetime.datetime(2026, 10, 9, 15, 0, 0).timestamp()))   # 固定の「今」（ローカル時刻の午後）
TODAY = datetime.date.fromtimestamp(NOW).isoformat()
TWO_AGO = (datetime.date.fromtimestamp(NOW) - datetime.timedelta(days=2)).isoformat()
SECRET_SESSION = "sess-SECRET-1234"
SECRET_DEVICE = "d_0123456789ab"
SECRET_BODY = "rm -rf /Users/someone/secret-project"


def aid(n):
    return f"{n:02x}" * 16


class ApprovalFlowStatsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = ROOT / "tests" / "artifacts" / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
        cls.home = Path(tempfile.mkdtemp(prefix="flowstats_", dir=str(base)))
        cl = cls.home / ".claude"
        cl.mkdir()
        t = NOW - 3600

        def ask(n, level, reasons=(), kind="permission", ts=t):
            return {"v": 1, "ev": "ask", "tool": "Bash", "kind": kind, "level": level, "reasons": list(reasons),
                    "ts": int(ts), "askId": aid(n), "session": SECRET_SESSION}

        def decide(n, src, decision, after, ts=t, **kw):
            return dict({"v": 1, "ev": "decide", "src": src, "decision": decision, "reason": "", "ts": int(ts + after),
                         "askId": aid(n)}, **kw)

        hook = [
            ask(1, "remote"), decide(1, "remote", "allow", 12, mode="tap"),
            ask(2, "review"), decide(2, "remote", "allow", 30),                      # 無印＝R114 より前のパスキーの署名
            ask(3, "mac", ["delete"]), decide(3, "remote", "allow", 50, mode="sig"),
            ask(4, "mac", ["pipe-exec"]),                                            # 判定できない形＝Mac だけ・決定なし
            ask(5, "review"), decide(5, "relay", "deny", 20),
            ask(6, "review"), decide(6, "local", "allow", 5),
            ask(7, "remote"),                                                        # スマホの許可が窓切れ（daemon）
            ask(8, "review"), decide(8, "remote", "deny", 40, mode="tap", reason="off"),
            ask(9, "mac", kind="question"), decide(9, "relay", "deny", 9),
            ask(10, "remote", ts=NOW - 10 * 86400), decide(10, "remote", "allow", 3, ts=NOW - 10 * 86400, mode="tap"),
            ask(11, "review"), decide(11, "relay", "deny", 100),
            ask(12, "review"), decide(12, "relay", "deny", 60),
            ask(14, "review"), decide(14, "/Users/someone/x", "deny", 7),            # 入口が記号でない＝other
        ]
        lines = [json.dumps(r, ensure_ascii=False) for r in hook]
        lines[3:3] = ["not json", '{"ev": "ask", "askId": "' + aid(99)[:10], "[1, 2]", ""]
        (cl / "office_approvals_hook.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        rotated = [ask(13, "remote", ts=NOW - 2 * 86400), decide(13, "remote", "allow", 8, ts=NOW - 2 * 86400, mode="tap")]
        (cl / "office_approvals_hook.jsonl.1").write_text(
            "\n".join(json.dumps(r) for r in rotated) + "\n", encoding="utf-8")
        audit = [
            {"v": 1, "kind": "approve", "state": "refused", "reason": "expired", "askId": aid(7), "session": SECRET_SESSION,
             "device": SECRET_DEVICE, "summary": SECRET_BODY, "inputSha": "f" * 64, "reqId": "e" * 32, "ts": int(t + 200)},
            {"v": 1, "kind": "approve", "state": "granted", "mode": "sig", "askId": aid(3), "level": "mac",
             "session": SECRET_SESSION, "device": SECRET_DEVICE, "summary": SECRET_BODY, "ts": int(t + 50),
             "ux": {"e": "notif", "s": "ready-faceid", "ms": 4000, "q": 1500}},
            {"v": 1, "kind": "approve", "state": "refused", "reason": "/Users/someone/leak", "device": SECRET_DEVICE,
             "ts": int(t + 60), "ux": {"e": "notif", "s": "ready", "ms": 1, "q": 0, "text": SECRET_BODY}},
            {"v": 1, "kind": "enroll", "state": "granted", "fp": "AB12-CD34", "device": SECRET_DEVICE, "ts": int(t)},
            {"v": 1, "kind": "remote_set", "state": "refused", "reason": "not-enrolled", "device": SECRET_DEVICE,
             "ts": int(t)},
            {"v": 1, "kind": "sealed", "askId": aid(2), "session": SECRET_SESSION, "device": SECRET_DEVICE,
             "level": "review", "ts": int(t + 10)},
            {"v": 1, "kind": "approve", "state": "granted", "ts": int(NOW - 10 * 86400)},                  # 窓の外
        ]
        (cl / "office_approvals_audit.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in audit) + "\n{broken\n", encoding="utf-8")
        actions = [
            {"v": 1, "kind": "ask", "state": "sealed", "session": SECRET_SESSION, "device": SECRET_DEVICE, "ts": int(t)},
            {"v": 1, "kind": "ask", "state": "unenrolled", "session": SECRET_SESSION, "device": SECRET_DEVICE, "ts": int(t)},
            {"v": 1, "kind": "term", "state": "sealed", "session": SECRET_SESSION, "ts": int(t)},
            {"kind": "hire", "state": "done", "label": SECRET_BODY, "startedAt": int(t)},
        ]
        (cl / "office_actions_audit.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in actions) + "\n", encoding="utf-8")
        cls.before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in cl.iterdir()}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def rows(self, rep):
        return {(r["day"], r["level"], r["result"], r["src"]): r for r in rep["rows"]}

    def test_levels_results_and_entrances(self):
        rep = afs.collect(self.home, 7, NOW)
        rows = self.rows(rep)
        self.assertEqual(rep["totals"], {"remote": 3, "review": 7, "mac": 1, "unjudged": 1})
        self.assertEqual(rep["results"], {"allow-tap": 2, "allow-faceid": 2, "deny": 5, "expired": 1, "mac-answered": 2})
        self.assertEqual(rows[(TODAY, "remote", "allow-tap", "remote")]["n"], 1)
        self.assertEqual(rows[(TODAY, "review", "allow-faceid", "remote")]["n"], 1)       # 無印＝Face ID
        self.assertEqual(rows[(TODAY, "mac", "allow-faceid", "remote")]["n"], 1)
        self.assertEqual(rows[(TODAY, "unjudged", "mac-answered", "terminal")]["n"], 1)
        self.assertEqual(rows[(TODAY, "review", "mac-answered", "local")]["n"], 1)
        self.assertEqual(rows[(TODAY, "remote", "expired", "remote")]["n"], 1)
        self.assertEqual(rows[(TODAY, "review", "deny", "remote")]["n"], 1)               # スマホの許可を hook が拒否
        self.assertEqual(rows[(TODAY, "review", "deny", "other")]["n"], 1)                # 記号でない入口は other
        self.assertEqual(rows[(TWO_AGO, "remote", "allow-tap", "remote")]["n"], 1)        # `.1`（回った世代）も読む
        self.assertEqual(rep["questions"], [{"day": TODAY, "src": "relay", "n": 1}])     # 質問は段に入れない

    def test_seconds_median_and_p90(self):
        rows = self.rows(afs.collect(self.home, 7, NOW))
        relay_deny = rows[(TODAY, "review", "deny", "relay")]
        self.assertEqual((relay_deny["n"], relay_deny["timed"], relay_deny["median"], relay_deny["p90"]), (3, 3, 60, 100))
        tap = rows[(TODAY, "remote", "allow-tap", "remote")]
        self.assertEqual((tap["median"], tap["p90"]), (12, 12))
        for key in ((TODAY, "unjudged", "mac-answered", "terminal"), (TODAY, "remote", "expired", "remote")):
            self.assertEqual((rows[key]["timed"], rows[key]["median"], rows[key]["p90"]), (0, None, None), key)
        self.assertEqual(afs._pct([5, 1, 3, 2, 4, 6, 7, 8, 9, 10], 0.9), 9)

    def test_window_and_phone_side(self):
        one = afs.collect(self.home, 1, NOW)
        self.assertNotIn(TWO_AGO, {r["day"] for r in one["rows"]})
        self.assertEqual(one["totals"]["remote"], 2)
        rep = afs.collect(self.home, 7, NOW)
        phone = {(r["kind"], r["state"], r["mode"], r["reason"]): r["n"] for r in rep["phone"]}
        self.assertEqual(phone, {("approve", "refused", "-", "expired"): 1, ("approve", "granted", "sig", "-"): 1,
                                 ("approve", "refused", "-", "other"): 1, ("enroll", "granted", "-", "-"): 1,
                                 ("remote_set", "refused", "-", "not-enrolled"): 1, ("sealed", "sealed", "-", "-"): 1})
        self.assertEqual({(r["state"], r["n"]) for r in rep["askRequests"]}, {("sealed", 1), ("unenrolled", 1)})

    def test_card_ux_entries_states_and_seconds(self):
        """R116-S1: daemon の監査の ux（形が正しい行だけ）を入口×状態×結果で数え、見えてから押すまでと 5 秒の待ちの秒を出す。"""
        rep = afs.collect(self.home, 7, NOW)
        self.assertEqual([(r["entry"], r["state"], r["result"], r["n"], r["median"], r["wait"]) for r in rep["card"]],
                         [("notif", "ready-faceid", "granted", 1, 4.0, 1.5)])
        self.assertNotIn(SECRET_BODY, afs.render(rep))

    def test_cli_prints_numbers_only_and_reads_only(self):
        env = dict(os.environ, NO_COLOR="1")
        outs = []
        for extra in ([], ["--json"]):
            r = subprocess.run([sys.executable, str(TOOL), "--home", str(self.home), "--now", str(NOW), "--days", "7"] + extra,
                               capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            outs.append(r.stdout)
        self.assertIn("review", outs[0])
        self.assertIn("allow-faceid", outs[0])
        self.assertEqual(json.loads(outs[1])["totals"]["review"], 7)
        for out in outs:
            for leak in (SECRET_SESSION, "SECRET", SECRET_DEVICE, "/Users", "someone", "rm -rf", "Bash", "AB12-CD34",
                         "f" * 64, "e" * 32) + tuple(aid(n) for n in range(1, 15)) + tuple(aid(n)[:8] for n in range(1, 15)):
                self.assertNotIn(leak, out, leak)
        after = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in (self.home / ".claude").iterdir()}
        self.assertEqual(after, self.before, "監査のファイルを書き換えた／足した")

    def test_an_unreadable_audit_is_not_a_missing_one(self):
        """R142-S1-0（作りを小さく）: 監査が在るのに読めない（ハードリンク・リンク・FIFO）なら数を出さない＝ReadError・CLI は終了 3。"""
        for broken in ("hardlink", "symlink", "fifo"):
            home = _tmp_home("flowbad_")
            self.addCleanup(shutil.rmtree, home, True)
            audit = home / ".claude" / "office_approvals_hook.jsonl"
            other = home / "elsewhere.jsonl"
            other.write_text(json.dumps({"ev": "ask", "askId": aid(1), "ts": int(NOW), "level": "remote"}) + "\n")
            {"hardlink": lambda: os.link(other, audit), "symlink": lambda: os.symlink(other, audit),
             "fifo": lambda: os.mkfifo(audit)}[broken]()
            with self.assertRaises(afs._FUNNEL.ReadError, msg=broken):
                afs.collect(home, 7, NOW)
            r = subprocess.run([sys.executable, str(TOOL), "--home", str(home), "--now", str(NOW)],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, r.stdout), (3, ""), (broken, r.stderr))
            self.assertIn("読めませんでした", r.stderr)


# ── R142-S1-0 ②: 計器 ─────────────────────────────────────────────────────────────

def _tmp_home(prefix):
    base = ROOT / "tests" / "artifacts" / ".tmp"
    base.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
    (home / ".claude").mkdir()
    return home


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FUNNEL = _load("office_funnel_stats_t", "server/office_funnel.py")


class ViaAndDangerReasonsTest(unittest.TestCase):
    """⑥ Mac の画面の入口（via）と危ない種類の理由の度数。"""

    @classmethod
    def setUpClass(cls):
        cls.home = _tmp_home("flowvia_")
        t = NOW - 1800

        def ask(n, level, reasons=(), kind="permission"):
            return {"v": 1, "ev": "ask", "tool": "Bash", "kind": kind, "level": level,
                    "reasons": list(reasons) if isinstance(reasons, (list, tuple)) else reasons,
                    "ts": int(t), "askId": aid(n), "session": SECRET_SESSION}

        def decide(n, src, decision, **kw):
            return dict({"v": 1, "ev": "decide", "src": src, "decision": decision, "reason": "", "ts": int(t + 5),
                         "askId": aid(n)}, **kw)

        rows = [
            ask(1, "review"), decide(1, "local", "allow", via="app-key"),
            ask(2, "remote"), decide(2, "local", "allow", via="app-click"),
            ask(3, "mac", ["delete", "network-send"]), decide(3, "local", "allow", via="app-armed"),
            ask(4, "review"), decide(4, "local", "allow", via="app-evil"),           # 表外＝印なしの local
            ask(5, "review"), decide(5, "local", "allow"),
            ask(6, "mac", ["delete"]),
            ask(7, "mac", ["pipe-exec", "delete"]),                                  # 判定できない理由が混じる＝unjudged
            ask(8, "mac", ["/Users/someone/x", "delete"]),                           # 記号でない理由＝other
            ask(9, "mac", ["delete", "delete"]),                                     # 1 件の中の重複は 1 回
            ask(10, "mac", kind="question"), decide(10, "local", "deny", via="app-key"),
            ask(11, "mac", "delete"),                                                # 理由が列でない＝数えない
            ask(12, "remote"), decide(12, "remote", "allow", mode="tap", via="app-key"),   # local でない via は入口にしない
            ask(13, "review"), decide(13, "app-key", "deny"),                        # 崩れた行＝生の src に画面の記号（other）
        ]
        (cls.home / ".claude" / "office_approvals_hook.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_mac_entrances_from_via(self):
        rep = afs.collect(self.home, 1, NOW)
        rows = {(r["level"], r["result"], r["src"]): r["n"] for r in rep["rows"]}
        self.assertEqual(rows[("review", "mac-answered", "app-key")], 1)
        self.assertEqual(rows[("remote", "mac-answered", "app-click")], 1)
        self.assertEqual(rows[("mac", "mac-answered", "app-armed")], 1)
        self.assertEqual(rows[("review", "mac-answered", "local")], 2)                 # 表外の via と印なし
        self.assertEqual(rows[("remote", "allow-tap", "remote")], 1)
        self.assertEqual(rep["questions"], [{"day": TODAY, "src": "app-key", "n": 1}])
        self.assertIn("Mac の画面の入口（許可の掲示）: local 2・app-key 1・app-click 1・app-armed 1", afs.render(rep))

    def test_raw_src_is_checked_against_the_hook_values(self):
        """見直し medium: 生の src は hook が書く 3 つ（remote・relay・local）だけで検める＝src に画面の記号が入った崩れた行は
        画面の入口に数えない（other）。画面の入口を返せるのは local の via だけ。"""
        rows = {(r["level"], r["result"], r["src"]): r["n"] for r in afs.collect(self.home, 1, NOW)["rows"]}
        self.assertEqual(rows.get(("review", "deny", "other")), 1, rows)
        self.assertNotIn(("review", "deny", "app-key"), rows)
        self.assertEqual([afs.entry_of(d) for d in ({"src": "app-key"}, {"src": "app-click", "via": "app-click"},
                                                    {"src": "local", "via": "app-armed"}, {"src": None}, {"src": "relay"})],
                         ["other", "other", "app-armed", "other", "relay"])

    def test_danger_reasons_use_the_fixed_symbols(self):
        rep = afs.collect(self.home, 1, NOW)
        self.assertEqual([(r["level"], r["reason"], r["n"]) for r in rep["dangerReasons"]],
                         [("mac", "delete", 4), ("mac", "network-send", 1), ("mac", "other", 1),
                          ("unjudged", "delete", 1), ("unjudged", "pipe-exec", 1)])
        self.assertTrue(set(r["reason"] for r in rep["dangerReasons"]) <= set(afs._POLICY.REASONS) | {"other"})
        text = afs.render(rep)
        self.assertIn("危ない種類の理由（掲示の数）: mac:delete 4", text)
        for leak in ("/Users", "someone", SECRET_SESSION, aid(8)):
            self.assertNotIn(leak, text + json.dumps(rep, ensure_ascii=False), leak)


class FunnelFileTest(unittest.TestCase):
    """⑦ server/office_funnel.py: 表・度数の枠・書き方（0600・リンクを辿らない・表に無い物は書かない・上限で落とす・起動時の掃除）。"""

    def setUp(self):
        self.home = _tmp_home("funnelfile_")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.path = Path(FUNNEL.path_of(self.home))

    def rows(self):
        return FUNNEL.read_rows(self.home)

    def put(self, *stamps, broken=False):
        """計器のファイルを直接置く（ts ごとに 1 行・broken なら読めない行も 1 つ）。"""
        lines = [json.dumps({"v": 1, "ts": int(t), "ev": "notif_open"}) for t in stamps] + (["{broken"] if broken else [])
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(self.path, 0o600)

    def test_bins_have_the_planned_edges(self):
        """枠は (下端, 上端]＝上端を含む（見直し medium: ちょうど 100 ms を予算超過にしない）。"""
        self.assertEqual([FUNNEL.bin_of(s) for s in (0, 0.0999, 0.1, 0.1001, 0.39, 0.4, 0.41, 0.8, 0.81, 2.99, 3.0, 3.01,
                                                     59.9, 60, 60.01, 1e9)],
                         ["le0.1", "le0.1", "le0.1", "0.1-0.2", "0.2-0.4", "0.2-0.4", "0.4-0.8", "0.4-0.8", "0.8-1.5",
                          "1.5-3", "1.5-3", "3-6", "15-60", "15-60", "gt60", "gt60"])
        self.assertEqual(len(FUNNEL.BINS), len(FUNNEL.BIN_EDGES) + 1)
        self.assertEqual([FUNNEL.parse_ui({"ev": "delay_reply", "ms": ms})[0]["bin"] for ms in (100, 101)], ["le0.1", "0.1-0.2"])

    def test_parse_ui_takes_only_table_names_and_ms(self):
        ok = {json.dumps(d): FUNNEL.parse_ui(d)[0] for d in (
            {"ev": "key", "ms": 523}, {"ev": "click", "ms": 99.6}, {"ev": "notif_open"}, {"ev": "misallow"},
            {"ev": "delay_reply", "ms": 0})}
        self.assertEqual(list(ok.values()), [{"ev": "key", "bin": "0.4-0.8"}, {"ev": "click", "bin": "le0.1"},
                                             {"ev": "notif_open"}, {"ev": "misallow"}, {"ev": "delay_reply", "bin": "le0.1"}])
        for bad in ({}, [], "key", {"ev": "ask_seen"}, {"ev": "evil"}, {"ev": "KEY"}, {"ev": "key", "ms": "5"},
                    {"ev": "key", "ms": -1}, {"ev": "key", "ms": 3600001}, {"ev": "key", "ms": True},
                    {"ev": "key", "ms": float("nan")}, {"ev": "key", "ms": float("inf")}, {"ev": "notif_open", "ms": 5},
                    {"ev": "key", "ms": 10 ** 400}, {"ev": "key", "ms": -10 ** 400},       # 見直し medium: 巨大な整数も例外にしない
                    {"ev": "key", "ms": 5, "text": "rm -rf /"}, {"ev": "key", "session": SECRET_SESSION}):
            rec, why = FUNNEL.parse_ui(bad)
            self.assertIsNone(rec, repr(bad)[:60])
            self.assertTrue(why, repr(bad)[:60])

    def test_append_refuses_a_hard_link(self):
        """見直し high: 計器の道筋が別のファイル（transcript など）へのハードリンクなら、書かない・権限も変えない（st_nlink が 1 でない）。"""
        victim = self.home / "transcript.jsonl"
        victim.write_text("keep\n", encoding="utf-8")
        os.chmod(victim, 0o644)
        os.link(victim, FUNNEL.path_of(self.home))
        self.assertFalse(FUNNEL.append(self.home, "notif_open", now=NOW))
        self.assertEqual((victim.read_text(encoding="utf-8"), os.stat(victim).st_mode & 0o777), ("keep\n", 0o644))

    def test_a_full_file_gets_no_more(self):
        """固い上限（MAX_BYTES）に達したファイルには足さない（落とす・太り続けない）。常駐は回さない＝世代は 1 本のまま。"""
        with mock.patch.object(FUNNEL, "MAX_BYTES", 300):
            wrote = [FUNNEL.append(self.home, "misallow", now=NOW) for _ in range(30)]
            self.assertIn(False, wrote, "上限に達しても足し続けた")
            size = self.path.stat().st_size
            self.assertTrue(300 <= size < 300 + 64, f"上限を超えて書いた・上限まで書いていない: {size}")
            self.assertFalse(FUNNEL.append(self.home, "notif_open", now=NOW + 30 * 86400))
            self.assertEqual(self.path.stat().st_size, size, "上限に達したまま太った")
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [FUNNEL.FILE_NAME], "書くときに世代を作った")

    def test_a_short_write_is_not_a_success(self):
        """行の一部だけ書けた（os.write の戻りが行の長さより短い＝ディスクの満杯など）は成功にしない＝False。"""
        real = os.write
        with mock.patch.object(FUNNEL.os, "write", side_effect=lambda fd, b: real(fd, b[:5])):
            self.assertFalse(FUNNEL.append(self.home, "misallow", now=NOW))
        self.assertTrue(FUNNEL.append(self.home, "notif_open", now=NOW))

    def test_reader_refuses_links_fifos_and_big_files_but_not_missing_ones(self):
        """読み手もリンク（シンボリック・ハード）・FIFO を読まない（止まらない）・大きすぎるファイルは読まない＝ReadError（「無い」とは別）。
        無いファイルは空。"""
        self.assertEqual(self.rows(), [])
        other = self.home / "elsewhere.jsonl"
        other.write_text('{"v": 1, "ts": 1, "ev": "misallow"}\n', encoding="utf-8")
        for make in (lambda: os.symlink(other, self.path), lambda: os.link(other, self.path), lambda: os.mkfifo(self.path)):
            make()
            t0 = time.monotonic()
            with self.assertRaises(FUNNEL.ReadError):
                self.rows()
            self.assertLess(time.monotonic() - t0, 5, "FIFO で止まった")
            os.unlink(self.path)
        FUNNEL.append(self.home, "misallow", now=NOW)
        with mock.patch.object(FUNNEL, "READ_MAX", 10):
            with self.assertRaises(FUNNEL.ReadError):
                self.rows()
        self.assertEqual([r["ev"] for r in self.rows()], ["misallow"])

    def test_append_writes_only_table_values_0600(self):
        self.assertTrue(FUNNEL.append(self.home, "key", now=NOW, bin="0.4-0.8"))
        self.assertTrue(FUNNEL.append(self.home, "ask_seen", now=NOW, kind="permission", level="unjudged", mac=1, bin="3-6"))
        for ev, fields in (("evil", {}), ("key", {"bin": "0.5"}), ("key", {"text": "rm -rf /"}),
                           ("ask_seen", {"mac": True}), ("ask_seen", {"mac": 1.0}), ("ask_seen", {"kind": "plan"}),
                           ("ask_seen", {"level": "high"})):
            self.assertFalse(FUNNEL.append(self.home, ev, now=NOW, **fields), (ev, fields))
        self.assertEqual(self.rows(), [{"v": 1, "ts": int(NOW), "ev": "key", "bin": "0.4-0.8"},
                                       {"v": 1, "ts": int(NOW), "ev": "ask_seen", "kind": "permission",
                                        "level": "unjudged", "mac": 1, "bin": "3-6"}])
        self.assertEqual(os.stat(FUNNEL.path_of(self.home)).st_mode & 0o777, 0o600)

    def test_append_does_not_follow_a_link(self):
        target = self.home / "elsewhere.txt"
        target.write_text("keep\n", encoding="utf-8")
        os.symlink(target, FUNNEL.path_of(self.home))
        self.assertFalse(FUNNEL.append(self.home, "notif_open", now=NOW))
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

    def test_writer_only_appends_and_startup_prune_drops_old_lines(self):
        """常駐は足すだけ（14 日より古い行があっても書くときに回さない）。古い行と読めない行は起動時の掃除（prune）で 1 回だけ除く
        （0600 のまま・中身が変わらなければ置き換えない）。"""
        old = NOW - FUNNEL.KEEP_SEC - 60
        self.assertTrue(FUNNEL.append(self.home, "misallow", now=old))
        self.assertTrue(FUNNEL.append(self.home, "notif_open", now=NOW))
        self.assertEqual([r["ev"] for r in self.rows()], ["misallow", "notif_open"])
        with self.path.open("a", encoding="utf-8") as f:
            f.write("{broken\n")
        self.assertTrue(FUNNEL.prune(self.home, now=NOW))
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines(),
                         [json.dumps({"v": 1, "ts": int(NOW), "ev": "notif_open"}, separators=(",", ":"))])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        ino = os.stat(self.path).st_ino
        self.assertFalse(FUNNEL.prune(self.home, now=NOW), "変える物が無いのに置き換えた")
        self.assertEqual(os.stat(self.path).st_ino, ino)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [FUNNEL.FILE_NAME], "一時ファイルが残った")

    def test_prune_trims_to_half_the_cap_from_the_new_side(self):
        """掃除の後も上限に達しているなら、新しい側を残して上限の半分まで削る（行の途中で切らない）。"""
        self.put(*[NOW - 3600 + i for i in range(40)])
        with mock.patch.object(FUNNEL, "MAX_BYTES", 600):
            self.assertTrue(FUNNEL.prune(self.home, now=NOW))
            data = self.path.read_bytes()
            self.assertLessEqual(len(data), 300)
        stamps = [json.loads(x)["ts"] for x in data.decode().splitlines()]
        self.assertTrue(stamps and stamps[-1] == int(NOW - 3600 + 39), stamps)
        self.assertEqual(stamps, list(range(stamps[0], stamps[-1] + 1)), "新しい側の続きの行だけを残していない")

    def test_prune_never_touches_another_file(self):
        """掃除は確かめた fd の中だけで直す: ハードリンク・シンボリックリンクの道筋は直さない（どちらも元のまま）・
        開いた後に道筋が別のファイルへ替わっても、その別のファイルには触らない。"""
        victim = self.home / "victim.jsonl"
        victim.write_text(json.dumps({"v": 1, "ts": 1, "ev": "misallow"}) + "\n", encoding="utf-8")
        for make in (lambda: os.link(victim, self.path), lambda: os.symlink(victim, self.path)):
            make()
            self.assertFalse(FUNNEL.prune(self.home, now=NOW))                # 古い行がある＝掃除したい形でも直さない
            self.assertEqual(os.stat(self.path).st_ino, os.stat(victim).st_ino, "リンクの道筋を置き換えた")
            self.assertEqual(json.loads(victim.read_text())["ts"], 1, "リンク先の中身を書き換えた")
            os.unlink(self.path)
        self.put(NOW - FUNNEL.KEEP_SEC - 60, NOW)
        swapped = self.home / "swapped.jsonl"
        swapped.write_text("other\n", encoding="utf-8")
        real = FUNNEL._read_all

        def read_then_swap(fd, cap):
            data = real(fd, cap)
            os.replace(swapped, self.path)                                    # 開いた後に道筋が別のファイルへ替わる
            return data

        with mock.patch.object(FUNNEL, "_read_all", read_then_swap):
            FUNNEL.prune(self.home, now=NOW)
        self.assertEqual(self.path.read_text(), "other\n", "開いた後に替わったファイルを書き換えた")
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [FUNNEL.FILE_NAME], "ほかのファイルを作った")

    def test_prune_touches_the_path_only_once(self):
        """見直し 3 回目 high: 道筋を確かめた後に道筋で触る操作を残さない＝道筋の操作は計器を開く 1 回だけ（一時ファイル・lstat・
        replace・rename・unlink・link は使わない）。同じ inode のまま中身だけ直る。"""
        self.put(NOW - FUNNEL.KEEP_SEC - 60, NOW)
        ino, calls, me = os.stat(self.path).st_ino, [], threading.get_ident()

        def spy(name, real):
            def call(*a, **k):
                if threading.get_ident() == me:
                    calls.append((name, str(a[0]) if a else None))
                return real(*a, **k)
            return call

        with contextlib.ExitStack() as stack:
            for name in ("open", "lstat", "stat", "replace", "rename", "unlink", "remove", "link", "symlink"):
                stack.enter_context(mock.patch.object(FUNNEL.os, name, spy(name, getattr(os, name))))
            self.assertTrue(FUNNEL.prune(self.home, now=NOW))
        self.assertEqual(calls, [("open", FUNNEL.path_of(self.home))])
        self.assertEqual(os.stat(self.path).st_ino, ino, "置き換えた（同じ inode の中で直していない）")
        self.assertEqual([r["ts"] for r in self.rows()], [int(NOW)])

    def test_prune_keeps_only_table_rows_rebuilt_from_checked_dicts(self):
        """見直し 3 回目 medium: 掃除が残すのは、事象名・鍵・値が表に合う行だけ（v は 1・ts は整数）。残す行は検めた dict から
        書き直す＝よその JSONL の行（本文・パス・id つき）は日時が新しくても残らない。正規の行だけのファイルは書き直さない。"""
        t = int(NOW)
        good = [{"v": 1, "ts": t, "ev": "ask_seen", "kind": "permission", "bin": "3-6", "level": "mac", "mac": 1},
                {"v": 1, "ts": t, "ev": "notif_open"}]
        bad = [{"v": 1, "ts": t, "ev": "misallow", "session": SECRET_SESSION, "text": SECRET_BODY},
               {"v": 1, "ts": t, "ev": "evil"}, {"v": 1, "ts": t, "ev": "key", "bin": "0.5"},
               {"v": 2, "ts": t, "ev": "misallow"}, {"v": True, "ts": t, "ev": "misallow"},
               {"v": 1, "ts": float(t), "ev": "misallow"}, {"v": 1, "ts": str(t), "ev": "misallow"},
               {"v": 1, "ts": True, "ev": "misallow"}, {"v": 1, "ts": 10 ** 30, "ev": "misallow"},
               {"v": 1, "ts": t, "ev": "misallow", "now": 1}, {"v": 1, "ts": t, "ev": "ask_seen", "mac": True},
               [1, 2], "text"]
        lines = [json.dumps(r) for r in good[:1] + bad + good[1:]]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertTrue(FUNNEL.prune(self.home, now=NOW))
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(text.splitlines(), [json.dumps(r, separators=(",", ":")) for r in good])
        for leak in (SECRET_SESSION, "SECRET", "rm -rf", "evil", "now"):
            self.assertNotIn(leak, text, leak)
        before = (self.path.read_bytes(), os.stat(self.path).st_mtime_ns)
        self.assertFalse(FUNNEL.prune(self.home, now=NOW), "正規の行だけのファイルを書き直した")
        self.assertEqual((self.path.read_bytes(), os.stat(self.path).st_mtime_ns), before)

    def test_long_lines_are_not_parsed(self):
        """見直し 3 回目 medium: 正規の行の最大長（LINE_MAX）を超える行は、掃除も読み手も JSON を読まずに捨てる（Python 3.9 は長い
        十進の整数の変換に上限が無い）。監査は LOG_LINE_MAX まで読む（監査の正規の行は計器より長い）。"""
        long_good = '{"v":1,"ts":%d,"ev":"misallow"%s}' % (int(NOW), " " * FUNNEL.LINE_MAX)      # 形は正しいが長すぎる
        huge_int = '{"v":1,"ts":%s,"ev":"misallow"}' % ("9" * 5000)
        self.path.write_text("\n".join([long_good, huge_int, json.dumps({"v": 1, "ts": int(NOW), "ev": "notif_open"})]) + "\n",
                             encoding="utf-8")
        seen = []

        def loads(s, *a, **k):
            seen.append(len(s))
            return json.loads(s, *a, **k)

        with mock.patch.object(FUNNEL, "json", types.SimpleNamespace(loads=loads, dumps=json.dumps)):
            self.assertEqual([r["ev"] for r in self.rows()], ["notif_open"])
            self.assertTrue(FUNNEL.prune(self.home, now=NOW))
            audit = b'{"ev":"ask","note":"' + b"x" * 1000 + b'"}\n' + b'{"ev":"ask","note":"' + b"x" * FUNNEL.LOG_LINE_MAX + b'"}\n'
            self.assertEqual(len(FUNNEL.parse_rows(audit, FUNNEL.LOG_LINE_MAX)), 1, "監査の正規の長さの行を捨てた")
            self.assertEqual(FUNNEL.parse_rows(audit), [], "計器の上限で監査の長い行を読んだ")
        self.assertTrue(seen and max(seen) <= FUNNEL.LOG_LINE_MAX, max(seen or [0]))
        self.assertEqual([r["ev"] for r in self.rows()], ["notif_open"])
        self.assertLessEqual(max(n for n in seen[:4]), FUNNEL.LINE_MAX, "長すぎる計器の行を JSON に渡した")

    def test_a_partial_rewrite_is_not_truncated(self):
        """掃除が全部は書けなかったときは切り詰めない（頭が新しく尻尾が古い形で残る＝読み手は壊れた行を飛ばす・次の起動でまた掃除する）。"""
        self.put(NOW - FUNNEL.KEEP_SEC - 60, NOW - FUNNEL.KEEP_SEC - 50, NOW)
        size = self.path.stat().st_size
        real = os.pwrite
        with mock.patch.object(FUNNEL.os, "pwrite", side_effect=lambda fd, b, off: real(fd, b[:10], off)):
            self.assertFalse(FUNNEL.prune(self.home, now=NOW))
        self.assertEqual(self.path.stat().st_size, size, "全部は書けなかったのに切り詰めた")
        self.assertTrue(FUNNEL.prune(self.home, now=NOW))                    # 次の起動でまた掃除する
        self.assertEqual([r["ts"] for r in self.rows()], [int(NOW)])

    def test_prune_failures_do_nothing(self):
        """掃除に失敗したら何もしない（例外を外へ出さない・元のまま）: 無い・FIFO・書けない・読めない。"""
        self.assertFalse(FUNNEL.prune(self.home, now=NOW))
        os.mkfifo(self.path)
        t0 = time.monotonic()
        self.assertFalse(FUNNEL.prune(self.home, now=NOW))
        self.assertLess(time.monotonic() - t0, 5, "FIFO で止まった")
        os.unlink(self.path)
        self.put(NOW - FUNNEL.KEEP_SEC - 60, NOW)
        before = self.path.read_bytes()
        for mode in (0o400, 0):
            os.chmod(self.path, mode)
            try:
                self.assertFalse(FUNNEL.prune(self.home, now=NOW))
            finally:
                os.chmod(self.path, 0o600)
            self.assertEqual(self.path.read_bytes(), before)

    def test_prune_runs_only_at_daemon_startup(self):
        """掃除を呼ぶのは常駐の main() だけ（serve を始める前・ポートを取れた後）。走査・中継の配達員・--dump では呼ばない。"""
        import ast
        callers = []
        for src in sorted((ROOT / "server").glob("*.py")) + sorted((ROOT / "tools").glob("*.py")):
            tree = ast.parse(src.read_text(encoding="utf-8"))
            for fn in ast.walk(tree):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for node in ast.walk(fn):
                        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "prune" \
                                and getattr(node.func.value, "id", None) in ("office_funnel", "F", "_FUNNEL"):   # 道具が読み込む名前も
                            callers.append((src.name, fn.name, node.lineno))
        self.assertEqual([(f, n) for f, n, _ in callers], [("office_server.py", "main")], callers)
        text = (ROOT / "server" / "office_server.py").read_text(encoding="utf-8")
        main = text[text.index("\ndef main():"):]
        self.assertLess(main.index("_OfficeHTTPServer(("), main.index("office_funnel.prune("), "ポートを取る前に掃除する")
        self.assertLess(main.index("office_funnel.prune("), main.index("srv.serve_forever()"), "serve の後に掃除する")
        self.assertLess(main.index("args.dump"), main.index("office_funnel.prune("), "--dump でも掃除する")


class FunnelApiTest(unittest.TestCase):
    """⑦ POST /api/funnel（Origin 必須・事象名と ms だけ）と、GET /api/office の ask_seen（askId ごとに 1 回・id を書かない）。"""

    @classmethod
    def setUpClass(cls):
        cls.home = _tmp_home("funnelapi_")
        cls.addClassCleanup(shutil.rmtree, cls.home, True)
        (cls.home / "office_config.json").write_text('{"projects": {}}\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "OFFICE_HOME": str(cls.home), "OFFICE_DATA": str(cls.home), "OFFICE_CONFIG": str(cls.home / "office_config.json"),
            "OFFICE_LANG": "ja", "OFFICE_SOURCES_CODEX": "0", "OFFICE_AGENTS_CLI": "0", "OFFICE_FAKE_MAC_IDLE": "5",
            "OFFICE_FAKE_NOTIFY": str(cls.home / "notify.log")})
        env.start()
        cls.addClassCleanup(env.stop)
        # 見直し 3 回目 medium: ほかのテストが先に office_server を import していると、道筋を import の時に決める部品（status_board・
        # projects_index・dialog_seal）が本物の HOME のまま sys.modules に残り、本物の GET /api/office がそれを読む＝この一時 HOME で読み込み直す
        # （test_pair_extend・test_approval_reply と同じ読み込み直し・終わったら元の組へ戻す）
        parts = ("status_board", "projects_index", "dialog_seal")
        saved = {m: sys.modules.pop(m) for m in parts if m in sys.modules}

        def restore():
            for m in parts:
                sys.modules.pop(m, None)
            sys.modules.update(saved)
        cls.addClassCleanup(restore)
        cls.office = _load("office_server_funnel_t", "server/office_server.py")

    def setUp(self):
        p = Path(FUNNEL.path_of(self.home))
        if p.exists():
            p.unlink()
        self.office.office_funnel._RATE.clear()

    def call(self, method, path, body=None, headers=None):
        raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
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
        h.client_address = ("127.0.0.1", 50000)
        h.headers, h.rfile, h.wfile = msg, io.BytesIO(raw), io.BytesIO()
        (h.do_POST if method == "POST" else h.do_GET)()
        head, _, rest = h.wfile.getvalue().partition(b"\r\n\r\n")
        try:
            out = json.loads(rest) if rest else None
        except ValueError:
            out = None
        return int(head.split(b"\r\n", 1)[0].split()[1]), out

    def rows(self):
        return FUNNEL.read_rows(self.home)

    def test_server_parts_read_the_test_home(self):
        """見直し 3 回目 medium: ほかのテストが先に office_server を import した後でも、道筋を import の時に決める部品は一時 HOME を見る
        （本物の ~/.claude を読まない・書かない）。tests.test_notify_report を先に並べて回すと、読み込み直しを外した版で赤。"""
        o = self.office
        for part in (o.status_board, o.projects_index, o.dialog_seal):
            self.assertEqual(Path(part._HOME), self.home, part.__name__)
        self.assertEqual(Path(o._HOME), self.home)

    def test_post_takes_table_events_and_writes_bins(self):
        for body in ({"ev": "key", "ms": 523}, {"ev": "notif_open"}, {"ev": "misallow"}, {"ev": "delay_reply", "ms": 42}):
            self.assertEqual(self.call("POST", "/api/funnel", body)[0], 200, body)
        got = self.rows()
        self.assertEqual([{k: v for k, v in r.items() if k != "ts"} for r in got],
                         [{"v": 1, "ev": "key", "bin": "0.4-0.8"}, {"v": 1, "ev": "notif_open"},
                          {"v": 1, "ev": "misallow"}, {"v": 1, "ev": "delay_reply", "bin": "le0.1"}])
        self.assertEqual(os.stat(FUNNEL.path_of(self.home)).st_mode & 0o777, 0o600)

    def test_post_with_a_huge_integer_ms_is_400(self):
        """見直し medium: JSON として正しい巨大な整数の ms は 400（float へ直す OverflowError で接続を切らない）。"""
        raw = b'{"ev": "key", "ms": 1' + b"0" * 400 + b"}"
        code, out = self.call("POST", "/api/funnel", raw)
        self.assertEqual((code, (out or {}).get("error")), (400, "bad ms"))
        self.assertEqual(self.rows(), [])

    def test_post_refuses_anything_else(self):
        for body in ({}, [], {"ev": "ask_seen"}, {"ev": "evil"}, {"ev": "key", "ms": "5"}, {"ev": "key", "ms": -1},
                     {"ev": "notif_open", "ms": 5}, {"ev": "key", "ms": 5, "text": "rm -rf /Users/someone"},
                     {"ev": "key", "session": SECRET_SESSION}, b'{"ev": "key", "ms": NaN}'):
            code, out = self.call("POST", "/api/funnel", body)
            self.assertEqual(code, 400, (body, out))
        self.assertEqual(self.rows(), [])
        self.assertFalse(Path(FUNNEL.path_of(self.home)).exists(), "断った POST がファイルを作った")

    def test_post_needs_a_browser_origin(self):
        for headers in ({"Origin": None}, {"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.call("POST", "/api/funnel", {"ev": "misallow"}, headers)[0], 403, headers)
        self.assertEqual(self.rows(), [])

    def test_post_rate_is_capped(self):
        with mock.patch.object(self.office.office_funnel, "UI_RATE", (3, 60.0)):
            codes = [self.call("POST", "/api/funnel", {"ev": "notif_open"})[0] for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])
        self.assertEqual(len(self.rows()), 3)

    def test_ask_seen_once_per_ask_without_ids(self):
        o, now = self.office, time.time()
        o._ASK_SEEN.clear()
        o._PROC_START = now - 60                                              # この daemon が 1 分前に起きた
        fresh = {"tool": "Bash", "kind": "permission", "askId": "a" * 32, "ts": now - 4.2, "level": "mac", "tags": ["delete"]}
        before = {"tool": "Bash", "kind": "permission", "askId": "b" * 32, "ts": o._PROC_START - 30}
        question = {"tool": "AskUserQuestion", "kind": "question", "askId": "c" * 32, "ts": now - 0.3}
        bot = {"tool": "office_ask", "kind": "question", "askId": "d" * 32, "ts": now - 1}
        data = {"macActive": 1, "employees": [
            {"session": SECRET_SESSION, "vendor": "claude", "ask": fresh},
            {"session": "sess-before", "vendor": "claude", "ask": before},
            {"session": "sess-question", "vendor": "claude", "ask": question},
            {"session": "bot-mailbox", "vendor": "bot", "ask": bot},
            {"session": "sess-noask", "vendor": "claude"}]}
        o._funnel_ask_seen(data, now=now)
        o._funnel_ask_seen(data, now=now + 9)                                  # 2 回目の GET では足さない
        got = [{k: v for k, v in r.items() if k != "ts"} for r in self.rows()]
        self.assertEqual(got, [{"v": 1, "ev": "ask_seen", "kind": "permission", "bin": "3-6", "level": "mac", "mac": 1},
                               {"v": 1, "ev": "ask_seen", "kind": "question", "bin": "0.2-0.4", "mac": 1}])
        text = Path(FUNNEL.path_of(self.home)).read_text(encoding="utf-8")
        for leak in ("a" * 32, "c" * 32, SECRET_SESSION, "delete", "Bash", "office_ask"):
            self.assertNotIn(leak, text, leak)

    def test_ask_seen_is_written_once_even_if_the_write_fails(self):
        """作りを小さく（本人裁定 2026-11-21）: 最初に画面へ返した時に「済み」にして 1 回だけ書く＝書けなかったらその 1 件は欠ける
        （次の GET で書き直さない）。書けなかった回数はメモリで数え、⚙ の診断（GET /api/diagnostics）に数だけ出る。"""
        o, now = self.office, time.time()
        o._ASK_SEEN.clear()
        o._PROC_START = now - 60
        o._ASK_SEEN_MISS[0] = 0
        self.addCleanup(o._invalidate_cache)                                    # 診断の GET の走査を次のテストへ残さない
        data = {"macActive": 0, "employees": [{"session": SECRET_SESSION, "vendor": "claude", "ask": {
            "tool": "Bash", "kind": "permission", "askId": "f" * 32, "ts": now - 4.2, "level": "review"}}]}
        calls = []

        def failing(*a, **k):
            calls.append(k.get("now"))
            return False

        with mock.patch.object(o.office_funnel, "append", failing):
            for later in (0, 9, 20):
                o._funnel_ask_seen(data, now=now + later)
        self.assertEqual((calls, self.rows(), o._ASK_SEEN_MISS[0]), ([now], [], 1), "書き損じた 1 件を書き直した")
        code, out = self.call("GET", "/api/diagnostics?lang=ja", headers={"Origin": None, "Content-Length": None,
                                                                          "Content-Type": None})
        self.assertEqual(code, 200)
        self.assertIn("掲示の出現を書けなかった 1 件", out["text"])
        o._ASK_SEEN_MISS[0] = 0
        self.assertNotIn("掲示の出現", self.call("GET", "/api/diagnostics?lang=ja", headers={
            "Origin": None, "Content-Length": None, "Content-Type": None})[1]["text"], "0 件でも行を出した")

    def test_concurrent_gets_write_ask_seen_once(self):
        """書く途中に別の GET が入っても、同じ 1 件を二重に書かない（書く前に「済み」にする）。"""
        o, now = self.office, time.time()
        o._ASK_SEEN.clear()
        o._PROC_START = now - 60
        data = {"employees": [{"session": "sess-x", "vendor": "claude", "ask": {
            "tool": "Bash", "kind": "permission", "askId": "9" * 32, "ts": now - 1}}]}
        real, calls = o.office_funnel.append, []

        def nested(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                o._funnel_ask_seen(data, now=now + 1)                         # 書いている最中にもう 1 本の GET
            return real(*a, **k)

        with mock.patch.object(o.office_funnel, "append", nested):
            o._funnel_ask_seen(data, now=now)
        self.assertEqual((len(calls), len(self.rows())), (1, 1))

    def test_get_office_writes_ask_seen_for_a_real_posting(self):
        """本物の走査（transcript＋掲示）→ GET /api/office → ask_seen が 1 行。2 回目の GET では足さない。"""
        o = self.office
        o._ASK_SEEN.clear()
        sess = "sess-funnel0001"
        proj = self.home / ".claude" / "projects" / "-tmp-demo"
        proj.mkdir(parents=True, exist_ok=True)
        (proj / f"{sess}.jsonl").write_text(json.dumps({"type": "assistant", "cwd": "/tmp/demo", "message": {
            "role": "assistant", "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "rm -rf build"}}]}})
            + "\n", encoding="utf-8")
        appr = self.home / ".claude" / "office_approvals"
        appr.mkdir(parents=True, exist_ok=True)
        aid_ = "e" * 32
        (appr / f"{sess}.{aid_}.json").write_text(json.dumps({
            "session": sess, "askId": aid_, "tool": "Bash", "kind": "permission", "title": "rm -rf build", "options": [],
            "cwd": "/tmp/demo", "ts": time.time() - 5, "deadline": time.time() + 600, "pid": 1,
            "level": "mac", "reasons": ["delete"], "tags": [], "inputCanon": "{}", "inputSha": "0" * 64}), encoding="utf-8")
        o._PROC_START = time.time() - 60
        o._invalidate_cache()                                                   # 前のテストの走査（診断の GET など）を使わない
        for _ in range(2):
            code, out = self.call("GET", "/api/office", headers={"Origin": None, "Content-Length": None, "Content-Type": None})
            self.assertEqual(code, 200)
            self.assertTrue(any((e.get("ask") or {}).get("askId") == aid_ for e in out["employees"]), "前提: 掲示が office に無い")
            o._invalidate_cache()                                               # 次の GET も走査し直す（同じ掲示を 2 回返す）
        rows = [r for r in self.rows() if r.get("ev") == "ask_seen"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual((rows[0]["kind"], rows[0]["level"], rows[0]["mac"]), ("permission", "mac", 1))
        self.assertIn(rows[0]["bin"], ("3-6", "6-15"))


class FunnelReportTest(unittest.TestCase):
    """⑧ tools/funnel_report.py: 4 つの分母を混ぜない数え・遅れの度数・終了コード（0 進む・1 止まる・2 データ不足）。"""

    REPORT = ROOT / "tools" / "funnel_report.py"
    FR = _load("funnel_report_t", "tools/funnel_report.py")
    IN_WINDOW = NOW - 3600

    def iso(self, ts):
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def make(self, funnel=(), rich=False):
        """一時 HOME（funnel＝[(事象, 度数の枠 or None)]）。rich は hook の監査・hook の記録・会話の記録・監査も置く。"""
        home = _tmp_home("funnelrep_")
        self.addCleanup(shutil.rmtree, home, True)
        for ev, b in funnel:
            self.assertTrue(FUNNEL.append(home, ev, now=self.IN_WINDOW, **({"bin": b} if b else {})))
        if not rich:
            return home
        cl, t = home / ".claude", self.IN_WINDOW
        hook = [
            {"ev": "ask", "kind": "permission", "askId": aid(1), "ts": t, "session": SECRET_SESSION},
            {"ev": "decide", "src": "local", "decision": "allow", "via": "app-key", "askId": aid(1), "ts": t + 3},
            {"ev": "ask", "kind": "permission", "askId": aid(2), "ts": t},
            {"ev": "decide", "src": "local", "decision": "allow", "askId": aid(2), "ts": t + 3},
            {"ev": "ask", "kind": "permission", "askId": aid(3), "ts": t},
            {"ev": "decide", "src": "remote", "decision": "allow", "mode": "tap", "askId": aid(3), "ts": t + 3},
            {"ev": "ask", "kind": "permission", "askId": aid(4), "ts": t},
            {"ev": "ask", "kind": "question", "askId": aid(5), "ts": t},
            {"ev": "decide", "src": "local", "decision": "deny", "via": "app-click", "askId": aid(5), "ts": t + 3},
            {"ev": "ask", "kind": "permission", "askId": aid(6), "ts": NOW - 30 * 86400},        # 窓の外
        ]
        (cl / "office_approvals_hook.jsonl").write_text("\n".join(json.dumps(r) for r in hook) + "\n", encoding="utf-8")
        for kind, mac in (("permission", 1), ("permission", 1), ("permission", 0), ("question", 1)):
            FUNNEL.append(home, "ask_seen", now=t, kind=kind, mac=mac, bin="3-6")
        proj = cl / "projects" / "-Users-someone-secret-project"
        proj.mkdir(parents=True)

        def user(src, ep="cli", kind="human", ts=t, **kw):
            return dict({"type": "user", "entrypoint": ep, "origin": {"kind": kind}, "promptSource": src,
                         "timestamp": self.iso(ts), "message": {"role": "user", "content": "秘密の本文 rm -rf /"},
                         "cwd": "/Users/someone/secret-project", "sessionId": "sess-cli-0001"}, **kw)

        rows = [user("typed"), user("typed"), user("typed"), user("queued"), user("queued"),
                user("typed", ep="sdk-cli"), user("typed", kind="peer"), user("typed", isSidechain=True),
                user("typed", isMeta=True), user("typed", ts=NOW - 30 * 86400), user("suggestion_accepted")]
        (proj / "sess-cli-0001.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                                  encoding="utf-8")
        (proj / "sess-sdk-0002.jsonl").write_text(json.dumps(user("sdk", ep="sdk-cli")) + "\n", encoding="utf-8")
        ev = cl / "office_events"
        ev.mkdir()
        starts = [("startup", "sess-cli-0001", t), ("resume", "sess-cli-0001", t + 60), ("startup", "sess-sdk-0002", t),
                  ("startup", "sess-gone-0003", t), ("compact", "sess-cli-0001", t), ("startup", "sess-cli-0001", NOW - 30 * 86400)]
        by_day = {}
        for src, sid, ts in starts:
            by_day.setdefault(datetime.date.fromtimestamp(ts).isoformat(), []).append(
                {"v": 1, "ts": ts, "ev": "SessionStart", "sid": sid, "src": src})
        for day, rs in by_day.items():
            (ev / f"{day}.jsonl").write_text("\n".join(json.dumps(r) for r in rs) + "\n", encoding="utf-8")
        audit = [{"kind": "term_open", "ts": t}, {"kind": "host_open", "ts": t}, {"kind": "term_resume", "ts": t},
                 {"kind": "term", "state": "sealed", "ts": t}, {"kind": "term_open", "ts": NOW - 30 * 86400}]
        (cl / "office_actions_audit.jsonl").write_text("\n".join(json.dumps(r) for r in audit) + "\n", encoding="utf-8")
        return home

    def healthy(self):
        return [("delay_reply", "le0.1")] * 20 + [("key", "0.2-0.4")] * 12 + [("key", "0.4-0.8")] * 8

    def report(self, home):
        return self.FR.collect(home, 7, NOW)

    def test_denominators_are_kept_apart(self):
        rep = self.report(self.make(self.healthy(), rich=True))
        self.assertEqual(rep["permission"], {"asks": 4, "mac": 2, "via": {"none": 1, "app-key": 1, "app-click": 0, "app-armed": 0},
                                             "seen": 3, "seenMacActive": 2})
        self.assertEqual((rep["question"]["asks"], rep["question"]["mac"], rep["question"]["via"]["app-click"]), (1, 1, 1))
        self.assertEqual(rep["instruction"], {"typed": 3, "queued": 2, "app": None, "unreadableTranscripts": 0})
        self.assertEqual(rep["start"], {"new": 1, "resume": 1, "nonInteractive": 1, "unknown": 1, "app": 3,
                                        "appKinds": {"term_open": 1, "host_open": 1, "term_resume": 1}})
        self.assertEqual((rep["delays"]["show"]["n"], rep["delays"]["show"]["p90"]), (4, "3-6"))

    def test_exit_codes(self):
        cases = [
            ([], self.FR.SHORT, []),                                                                  # 何も無い
            ([("delay_reply", "le0.1")] * 19 + [("key", "0.2-0.4")] * 19, self.FR.SHORT, []),          # どちらも 20 件に届かない
            (self.healthy(), self.FR.GO, []),
            (self.healthy() + [("misallow", None)], self.FR.STOP, ["misallow"]),
            ([("delay_reply", "le0.1")] * 18 + [("delay_reply", "0.1-0.2")] * 2, self.FR.STOP, ["reply-p95"]),
            ([("delay_reply", "le0.1")] * 19 + [("delay_reply", "0.1-0.2")], self.FR.GO, []),        # 5% ちょうどは p95 の内
            ([("key", "0.4-0.8")] * 11 + [("key", "0.8-1.5")] * 9, self.FR.STOP, ["press-peak"]),
            ([("key", "0.4-0.8")] * 10 + [("key", "0.8-1.5")] * 10, self.FR.STOP, ["press-peak"]),     # 同じ高さの山も山
            ([("click", "0.4-0.8")] * 30, self.FR.SHORT, []),                                         # クリックは山の判断に使わない
        ]
        for funnel, want, why in cases:
            rep = self.report(self.make(funnel))
            self.assertEqual((rep["answer"], rep["stop"]), (want, why), funnel[:3])

    def test_exactly_100ms_replies_are_within_budget(self):
        """見直し medium: 返事がちょうど 100 ms（画面は ms を整数に丸める）は予算の内＝進む。101 ms が 5% を超えれば止まる。"""
        keys = [("key", "0.2-0.4")] * 20
        for ms, want in ((100, self.FR.GO), (101, self.FR.STOP)):
            b = FUNNEL.parse_ui({"ev": "delay_reply", "ms": ms})[0]["bin"]
            self.assertEqual(self.report(self.make([("delay_reply", b)] * 20 + keys))["answer"], want, ms)

    def test_an_unreadable_meter_or_audit_is_not_a_missing_one(self):
        """在るのに読めない計器・監査（権限・シンボリックリンク・ハードリンク・FIFO）を「無い」と同じにしない＝終了 3（答えられない）。
        読めた分だけなら「進む」になる形（読めない側に「取り違えた」が入っているかもしれない）で確かめる。"""
        for broken in ("mode000", "symlink", "hardlink", "fifo", "hook-link", "hook-hardlink"):
            home = self.make(self.healthy())
            path = Path(FUNNEL.path_of(home))
            other = home / "elsewhere.jsonl"
            other.write_text(json.dumps({"v": 1, "ts": int(self.IN_WINDOW), "ev": "misallow"}) + "\n", encoding="utf-8")
            hook = home / ".claude" / "office_approvals_hook.jsonl"
            if broken == "mode000":
                os.chmod(path, 0)
                self.addCleanup(os.chmod, path, 0o600)
            elif broken in ("symlink", "hardlink", "fifo"):
                os.unlink(path)
                {"symlink": lambda: os.symlink(other, path), "hardlink": lambda: os.link(other, path),
                 "fifo": lambda: os.mkfifo(path)}[broken]()
            else:
                (os.symlink if broken == "hook-link" else os.link)(other, hook)
            with self.assertRaises(self.FR.F.ReadError, msg=broken):          # 日報が読み込んだ office_funnel の例外
                self.FR.collect(home, 7, NOW)
            r = subprocess.run([sys.executable, str(self.REPORT), "--home", str(home), "--now", str(NOW)],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 3, (broken, r.stdout, r.stderr))
            self.assertIn("読めませんでした", r.stderr)

    def test_a_full_meter_is_never_go(self):
        """読んだ時点で計器のファイルが固い上限に達していたら、常駐が落とした行がありうる＝「進む」（0）と言わない（2・理由 full）。
        上限の内なら進む。見つかった止める印（取り違えた）は上限でも止める（1）。"""
        home = self.make(self.healthy())
        size = Path(FUNNEL.path_of(home)).stat().st_size
        with mock.patch.object(self.FR.F, "MAX_BYTES", size):
            full = self.report(home)
        self.assertEqual((full["answer"], full["short"], full["full"]), (self.FR.SHORT, ["full"], True))
        self.assertIn("上限（4 MiB）に達している", self.FR.render(full))
        with mock.patch.object(self.FR.F, "MAX_BYTES", size + 1):
            self.assertEqual((self.report(home)["answer"], self.report(home)["full"]), (self.FR.GO, False))
        stop = self.make(self.healthy() + [("misallow", None)])
        with mock.patch.object(self.FR.F, "MAX_BYTES", 1):
            self.assertEqual(self.report(stop)["answer"], self.FR.STOP, "見つかった止める印は上限でも止める")

    def test_unreadable_transcripts_are_counted_without_opening(self):
        """2 回目の見直し low: 会話の記録の候補は lstat で見る＝FIFO・壊れたリンクは開かずに「読めなかった本数」へ数える（止まらない）。"""
        home = self.make(self.healthy(), rich=True)
        proj = home / ".claude" / "projects" / "-Users-someone-secret-project"
        os.mkfifo(proj / "pipe-0004.jsonl")
        os.symlink(home / "gone.jsonl", proj / "gone-0005.jsonl")
        t0 = time.monotonic()
        rep = self.report(home)
        self.assertLess(time.monotonic() - t0, 10, "FIFO で止まった")
        self.assertEqual(rep["instruction"]["unreadableTranscripts"], 2)
        self.assertEqual(rep["instruction"]["typed"], 3, "読めた会話の数が変わった")
        self.assertIn("読めなかった会話の記録 2 本", self.FR.render(rep))

    def test_hard_linked_transcripts_are_not_counted_twice(self):
        """見直し 3 回目 low: 同じ会話の記録のハードリンク（st_nlink が 1 でない）は開かずに「読めなかった本数」へ数える
        （同じ発話を 2 回数えない）。開く直前に増えたリンクも開いた fd で断る。"""
        home = self.make(self.healthy(), rich=True)
        proj = home / ".claude" / "projects" / "-Users-someone-secret-project"
        os.link(proj / "sess-cli-0001.jsonl", proj / "dup-0006.jsonl")
        rep = self.report(home)
        self.assertEqual((rep["instruction"]["typed"], rep["instruction"]["queued"]), (0, 0), "ハードリンクの会話を数えた")
        self.assertEqual(rep["instruction"]["unreadableTranscripts"], 2)
        self.assertIsNone(self.FR._open_regular(proj / "dup-0006.jsonl"), "開いた fd のリンク数を見ていない")

    def test_cli_answers_with_the_exit_code_reads_only_and_prints_no_body(self):
        homes = {self.FR.GO: self.make(self.healthy(), rich=True),
                 self.FR.STOP: self.make(self.healthy() + [("misallow", None)], rich=True),
                 self.FR.SHORT: self.make(rich=True)}
        for want, home in homes.items():
            before = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in home.rglob("*") if p.is_file()}
            for extra in ([], ["--json"]):
                r = subprocess.run([sys.executable, str(self.REPORT), "--home", str(home), "--now", str(NOW)] + extra,
                                   capture_output=True, text=True, env=dict(os.environ, NO_COLOR="1"), timeout=60)
                self.assertEqual(r.returncode, want, r.stdout + r.stderr)
                for leak in (SECRET_SESSION, "sess-cli-0001", "sess-gone", "秘密の本文", "rm -rf", "/Users", "someone",
                             "secret-project", aid(1), aid(5)):
                    self.assertNotIn(leak, r.stdout, leak)
            after = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in home.rglob("*") if p.is_file()}
            self.assertEqual(after, before, "日報がファイルを書き換えた／足した")
        bad = subprocess.run([sys.executable, str(self.REPORT), "--days", "x"], capture_output=True, text=True, timeout=60)
        self.assertEqual(bad.returncode, 3, "引数の誤りを「データ不足」（2）と取り違えさせない")


if __name__ == "__main__":
    unittest.main()
